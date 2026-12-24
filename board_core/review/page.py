# -*- coding: utf-8 -*-
"""交付总览页（``review.html``）—— 单页滚动 + 侧栏四个 section。

**页面的形状由视觉原型定**：左侧深色常驻目录（四个 section）、
顶部面包屑栏、hero 区、四个指标卡、下面三个专项 section
（需求与验收 / 变更与影响 / 质量与验证证据）。

**内容仍由数据定**：页面上的每个数字、每张表、每条问题都来自
``overview.build_overview`` 翻译出来的视图模型 —— 那是 ``delivery.build_model``
的派生物，**与落盘的 Markdown 同源**（同一个模型，只是两种呈现）。

**分页与筛选在浏览器里做**：所有行都渲染进 HTML（页面自包含，双击就能看），
JS 只负责"按页显示哪几行"与"按严重程度/关键词筛掉哪几条"。

只用标准库，**要求 Python 3.7+**。
"""

import re

from .model import to_text
from .acceptance import STATUS_PENDING, STATUS_PENDING_LABEL
from . import charts
from . import outline

# ── 样式（跟视觉原型一致） ────────────────────────────────────────────────

_CSS = """
:root {
  --navy-950: #0b1220;
  --navy-900: #111a2e;
  --navy-800: #1a2740;
  --ink-900: #172033;
  --ink-700: #3e4a61;
  --ink-500: #69758b;
  --ink-400: #8c96a8;
  --canvas: #f4f6fa;
  --surface: #ffffff;
  --surface-soft: #f8fafc;
  --line: #e3e8f0;
  --line-strong: #d4dce8;
  --primary: #5457d6;
  --primary-soft: #eeeeff;
  --teal: #0e8a78;
  --teal-soft: #e8f7f3;
  --amber: #a15c07;
  --amber-soft: #fff6df;
  --red: #c43f4c;
  --red-soft: #fff0f1;
  --blue: #3269b0;
  --blue-soft: #edf4fd;
  --shadow: 0 10px 30px rgba(24, 39, 75, .055);
  --sidebar: 248px;
}

* { box-sizing: border-box; }
html { scroll-behavior: smooth; scroll-padding-top: 88px; }
body {
  margin: 0;
  background: var(--canvas);
  color: var(--ink-900);
  font: 14px/1.65 -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  -webkit-font-smoothing: antialiased;
}
button, input { font: inherit; }
button, a { -webkit-tap-highlight-color: transparent; }
a { color: inherit; }
button:focus-visible, a:focus-visible, input:focus-visible, summary:focus-visible {
  outline: 3px solid rgba(84, 87, 214, .22);
  outline-offset: 3px;
}
.icon { width: 18px; height: 18px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; flex: 0 0 auto; }
.skip-link { position: fixed; left: 16px; top: -60px; z-index: 100; background: #fff; padding: 8px 14px; border-radius: 8px; }
.skip-link:focus { top: 16px; }

.sidebar {
  position: fixed;
  inset: 0 auto 0 0;
  z-index: 30;
  width: var(--sidebar);
  display: flex;
  flex-direction: column;
  padding: 28px 18px 20px;
  color: #dbe2f1;
  background: var(--navy-950);
  border-right: 1px solid rgba(255,255,255,.06);
  overflow-y: auto;
  overscroll-behavior: contain;
}
.sidebar::-webkit-scrollbar { width: 6px; }
.sidebar::-webkit-scrollbar-thumb { background: rgba(255,255,255,.14); border-radius: 3px; }
.side-label { padding: 0 12px; margin: 4px 0 9px; color: #66758f; font-size: 10px; font-weight: 700; letter-spacing: .15em; }
.side-nav { display: grid; gap: 2px; }
.side-nav a {
  position: relative; display: flex; align-items: center; gap: 11px;
  min-height: 43px; padding: 9px 12px; border-radius: 8px;
  color: #8f9cb3; text-decoration: none; font-size: 13px; transition: .18s ease;
}
.side-nav a:hover { color: #fff; background: rgba(255,255,255,.045); }
.side-nav a.active { color: #fff; background: rgba(100,103,224,.17); }
.side-nav a.active::before { content: ""; position: absolute; left: -18px; width: 3px; height: 22px; background: #8b8ef1; border-radius: 0 3px 3px 0; }
.nav-count { margin-left: auto; min-width: 20px; padding: 2px 6px; border-radius: 10px; color: #ffc2c7; background: rgba(196,63,76,.2); text-align: center; font-size: 10px; white-space: nowrap; }

/* 侧栏树 —— 篇是可展开的父节点，章挂在下面一层 */
.side-part { margin: 0; }
.side-part-btn {
  display: flex; align-items: center; gap: 8px; width: 100%; min-width: 0;
  margin: 12px 0 3px; padding: 6px 10px 6px 8px; border: 0; border-radius: 7px;
  background: transparent; color: #9fb0cc; cursor: pointer; text-align: left;
  font: 700 10.5px/1.4 inherit; letter-spacing: .1em; transition: .16s ease;
}
.side-part-btn:hover { color: #fff; background: rgba(255,255,255,.05); }
.side-part-btn:focus-visible { outline: 2px solid #8b8ef1; outline-offset: 1px; }
.side-part-caret { display: grid; place-items: center; width: 14px; height: 14px; flex: 0 0 auto; color: #6d7c96; transition: transform .18s ease; transform: rotate(-90deg); }
.side-part-caret .icon { width: 14px; height: 14px; }
/* 收起时箭头朝右，展开时朝下 */
.side-part[data-open="true"] .side-part-caret { transform: rotate(0deg); }
.side-part-no { flex: 0 0 auto; color: #6d7c96; font: 10px/1 ui-monospace, Consolas, monospace; letter-spacing: .06em; white-space: nowrap; }
.side-part-title { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.side-part-meta { flex: 0 0 auto; color: #5d6b83; font-size: 10px; font-weight: 500; letter-spacing: 0; white-space: nowrap; }
.side-part[data-open="true"] .side-part-meta { color: #7d8ba5; }
.side-part-children { display: none; margin: 0 0 4px 14px; padding: 2px 0 0 14px; border-left: 1px solid rgba(255,255,255,.08); }
.side-part[data-open="true"] .side-part-children { display: grid; gap: 2px; }
.side-nav .side-ch { min-height: 32px !important; padding: 6px 10px 6px 12px !important; gap: 8px !important; font-size: 12.5px !important; }
.side-nav .side-ch.active::before { left: -15px; }
.side-ch-title { flex: 1 1 auto; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.workspace { min-width: 0; margin-left: var(--sidebar); }
.topbar {
  position: sticky; top: 0; z-index: 20; height: 64px;
  display: flex; align-items: center; justify-content: space-between; gap: 20px;
  padding: 0 38px; background: rgba(244,246,250,.9); border-bottom: 1px solid rgba(212,220,232,.8);
  backdrop-filter: blur(14px);
}
.breadcrumb { display: flex; align-items: center; gap: 8px; min-width: 0; color: var(--ink-500); font-size: 12px; }
.breadcrumb strong { overflow: hidden; color: var(--ink-700); font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.top-actions { display: flex; align-items: center; gap: 8px; }
.button {
  display: inline-flex; align-items: center; justify-content: center; gap: 7px;
  min-height: 35px; padding: 6px 12px; border: 1px solid var(--line-strong); border-radius: 7px;
  color: var(--ink-700); background: var(--surface); cursor: pointer; text-decoration: none; font-size: 12px; transition: .16s ease;
}
.button:hover { color: var(--primary); border-color: #b7b9ec; background: #fbfbff; }
.button.primary { color: #fff; border-color: var(--primary); background: var(--primary); }
.button.primary:hover { background: #4649c3; }
.button .icon { width: 15px; height: 15px; }
.menu-button { display: none; }
.main { width: min(1400px, 100%); margin: 0 auto; padding: 30px 38px 70px; }

.hero { overflow: hidden; color: var(--ink-900); background: var(--surface); border: 1px solid var(--line); border-radius: 11px; box-shadow: var(--shadow); }
.hero-head { display: flex; align-items: center; justify-content: space-between; gap: 24px; padding: 14px 16px; }
.hero-head .eyebrow { margin-bottom: 0; }
.hero th:first-child, .hero td:first-child { width: 132px; }
.eyebrow { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; color: var(--primary); font-size: 10px; font-weight: 700; letter-spacing: .16em; text-transform: uppercase; }
.eyebrow::before { content: ""; width: 18px; height: 1px; background: currentColor; }
.hero-summary { margin: 0; padding: 14px 16px 0; max-width: 760px; color: var(--ink-700); font-size: 14px; line-height: 1.85; }
.hero-summary p { margin: 0 0 10px; }
.hero-summary p:last-child { margin-bottom: 0; }
.hero-meta { display: flex; flex-wrap: wrap; gap: 12px 25px; padding: 12px 16px; border-top: 1px solid var(--line); color: var(--ink-500); font-size: 11px; }
.hero-meta span { display: inline-flex; align-items: center; gap: 6px; }
.hero-meta .icon { width: 13px; height: 13px; }
.hero-meta code { color: var(--ink-700); font-family: ui-monospace, Consolas, monospace; }

.metric-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin: 16px 0; }
.metric { position: relative; min-width: 0; padding: 19px 20px 17px; background: var(--surface); border: 1px solid var(--line); border-radius: 11px; box-shadow: var(--shadow); }
.metric-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; color: var(--ink-500); font-size: 11px; }
.metric-icon { display: grid; place-items: center; width: 28px; height: 28px; border-radius: 7px; color: var(--primary); background: var(--primary-soft); }
.metric-icon.teal { color: var(--teal); background: var(--teal-soft); }
.metric-icon.amber { color: var(--amber); background: var(--amber-soft); }
.metric-icon.red { color: var(--red); background: var(--red-soft); }
.metric-icon .icon { width: 15px; height: 15px; }
.metric-value { margin-top: 8px; font-size: 26px; font-weight: 720; line-height: 1.25; letter-spacing: -.04em; }
.metric-value small { margin-left: 3px; color: var(--ink-500); font-size: 12px; font-weight: 400; letter-spacing: 0; }
/* 指标卡里的数字是入口 —— 点一下跳到对应的章/节。 */
.metric-link { color: inherit; text-decoration: none; }
.metric-link:hover { text-decoration: underline; text-decoration-color: var(--primary); text-underline-offset: 4px; }
.metric-jump { margin-left: 8px; color: var(--primary); font-size: 11px; font-weight: 500; letter-spacing: 0; vertical-align: middle; opacity: .55; }
.metric:hover .metric-jump { opacity: 1; }
.metric-detail { margin-top: 5px; overflow: hidden; color: var(--ink-500); font-size: 11px; text-overflow: ellipsis; white-space: nowrap; }

.overview-grid { display: grid; grid-template-columns: minmax(0, 1.2fr) minmax(320px, .8fr); gap: 16px; }
.panel { min-width: 0; padding: 22px; background: var(--surface); border: 1px solid var(--line); border-radius: 11px; box-shadow: var(--shadow); }
.panel-head { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 17px; }
.panel-title { display: flex; align-items: center; gap: 9px; margin: 0; font-size: 14px; font-weight: 700; }
.panel-title .icon { width: 16px; height: 16px; color: var(--ink-400); }
.text-link { display: inline-flex; align-items: center; gap: 4px; color: var(--primary); text-decoration: none; font-size: 11px; white-space: nowrap; }
.text-link:hover { text-decoration: underline; }
.text-link .icon { width: 13px; height: 13px; }
/* **正文里的跳转链接** —— 「见 6.3」这类交叉引用，点一下跳到那一节。 */
.md-link { color: var(--primary); text-decoration: none; border-bottom: 1px solid rgba(102,106,193,.32); }
.md-link:hover { border-bottom-color: var(--primary); }
.attention-list { display: grid; gap: 9px; }
.attention-item { display: grid; grid-template-columns: 30px minmax(0,1fr) auto; align-items: center; gap: 11px; padding: 12px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface-soft); text-decoration: none; }
a.attention-item:hover { border-color: #b7b9ec; background: #fbfbff; }
.attention-item.urgent { border-color: #f0d4d7; background: #fffafb; }
.attention-no { display: grid; place-items: center; width: 28px; height: 28px; border-radius: 7px; color: var(--ink-500); background: #edf0f5; font: 11px/1 ui-monospace, Consolas, monospace; }
.urgent .attention-no { color: var(--red); background: var(--red-soft); }
.attention-item strong { display: block; overflow: hidden; font-size: 12px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.attention-item p { margin: 2px 0 0; color: var(--ink-500); font-size: 11px; }
.attention-tags { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; }
.attention-filters { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; width: 100%; }
.chapter-filter { display: flex; align-items: center; gap: 6px; color: var(--ink-500); font-size: 11px; white-space: nowrap; }
.chapter-filter select { min-width: 210px; max-width: 280px; padding: 5px 28px 5px 8px; border: 1px solid var(--line-strong); border-radius: 5px; color: var(--ink-700); background: var(--surface); font: inherit; }
.tag { display: inline-flex; align-items: center; gap: 4px; padding: 2px 7px; border-radius: 4px; font-size: 10px; font-weight: 600; white-space: nowrap; }
.tag.red { color: var(--red); background: var(--red-soft); }
.tag.amber { color: var(--amber); background: var(--amber-soft); }
.tag.green { color: var(--teal); background: var(--teal-soft); }
.tag.blue { color: var(--blue); background: var(--blue-soft); }
.tag.gray { color: var(--ink-500); background: #eef1f5; }
.coverage-note { margin: 18px 0 0; padding-top: 13px; border-top: 1px solid var(--line); color: var(--ink-500); font-size: 10px; }
/* 两组的口径 —— 写在表头下面，读者一眼知道「功能性」指的是哪一类验证。 */
.group-scope { margin: 0; padding: 10px 16px 12px; color: var(--ink-500); font-size: 11px; line-height: 1.65; }

/* 0.4 验证覆盖 —— 横表：通过打钩，已验证 / 未验证给数 */
.verify-name { display: inline-flex; align-items: center; gap: 7px; color: var(--ink-700); font-size: 12px; font-weight: 600; white-space: nowrap; }
.verify-name .icon { width: 14px; height: 14px; color: var(--primary); }
.verification-total { margin: 0 0 10px; color: var(--ink-500); font-size: 11px; }
.md-sec .table-card + .table-card { margin-top: 12px; }

/* 各阶段总结 —— 折叠块：结论先露出来，正文点开看 */
.stage-list { display: grid; gap: 10px; }
.stage { padding: 12px 14px; border: 1px solid var(--line); border-radius: 9px; background: var(--surface-2, #fbfcfe); }
.stage summary { display: flex; align-items: baseline; gap: 10px; cursor: pointer; list-style: none; }
.stage summary::-webkit-details-marker { display: none; }
.stage-label { flex: none; color: var(--ink-500); font-size: 11px; font-weight: 700; }
.stage-headline { color: var(--ink-800, #1f2937); font-size: 12px; }
.stage-points { margin: 10px 0 0; padding-left: 18px; color: var(--ink-600, #4b5563); font-size: 12px; line-height: 1.7; }
.stage-body { margin-top: 10px; padding-top: 10px; border-top: 1px dashed var(--line); color: var(--ink-600, #4b5563); font-size: 13px; line-height: 1.7; }
.stage-body .md-p { margin: 6px 0; }
.stage-body .md-list { margin: 6px 0; }
.stage-meta { margin: 10px 0 0; color: var(--ink-500); font-size: 10px; }
.overview-grid + .panel { margin-top: 16px; }

.section { margin-top: 56px; }
.section-heading { display: flex; align-items: flex-end; justify-content: space-between; gap: 20px; margin-bottom: 16px; }
.section-heading-main { display: flex; align-items: flex-start; gap: 13px; }
.section-index { padding-top: 4px; color: var(--primary); font: 11px/1.4 ui-monospace, Consolas, monospace; }
.section-kicker { margin-bottom: 2px; color: var(--ink-400); font-size: 9px; font-weight: 700; letter-spacing: .15em; text-transform: uppercase; }
h2 { margin: 0; font-size: 20px; line-height: 1.4; letter-spacing: -.015em; }
.section-desc { margin: 5px 0 0; color: var(--ink-500); font-size: 12px; }
.section-stats { display: flex; gap: 17px; color: var(--ink-500); font-size: 11px; white-space: nowrap; }
.section-stats strong { margin-right: 3px; color: var(--ink-900); font-size: 15px; }
.section-stats .warn { color: var(--amber); }

/* ── 篇 / 章 / 小节（报告正文结构） ─────────────────────────────────── */
.part-head { display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap; padding: 0 0 13px 15px; border-bottom: 2px solid var(--line-strong); border-left: 4px solid var(--primary); }
.part-no { padding: 3px 8px; border-radius: 6px; color: var(--primary); background: var(--primary-soft); font: 11px/1.4 ui-monospace, Consolas, monospace; letter-spacing: .08em; }
.part-head h2 { font-size: 21px; }
.part-desc { color: var(--ink-500); font-size: 12.5px; }
.part-lead { margin: 14px 0 0; padding: 12px 15px; border-left: 3px solid var(--amber); background: var(--amber-soft); border-radius: 0 8px 8px 0; font-size: 12.5px; line-height: 1.65; color: var(--ink-700); }
/* 篇级总览 —— 每章一句话，句句取自正文。 */
.part-overview { margin: 16px 0 4px; padding: 14px 16px; background: var(--surface-soft); border: 1px solid var(--line); border-radius: 10px; }
.part-overview-title { color: var(--ink-400); font-size: 10px; font-weight: 700; letter-spacing: .14em; text-transform: uppercase; }
.part-overview-list { margin: 10px 0 0; padding: 0; list-style: none; display: grid; gap: 8px; }
.part-overview-list li { display: grid; grid-template-columns: 52px 150px minmax(0, 1fr) auto; align-items: baseline; gap: 10px; margin: 0; }
.po-no { color: var(--primary); font: 10.5px/1.5 ui-monospace, Consolas, monospace; }
.po-title { color: var(--ink-900); font-size: 12.5px; font-weight: 600; }
.po-text { color: var(--ink-500); font-size: 12px; line-height: 1.6; }
.po-from { color: var(--ink-400); font-size: 11px; white-space: nowrap; }
.chapter { margin-top: 28px; padding: 20px 22px 18px; background: var(--surface); border: 1px solid var(--line); border-radius: 14px; box-shadow: var(--shadow); }
.chapter-head { display: flex; align-items: center; gap: 9px; flex-wrap: wrap; margin: 0 0 2px; padding: 0 0 11px; border-bottom: 1px solid var(--line); }
.chapter-no { padding: 3px 9px; border-radius: 6px; color: var(--primary); background: var(--primary-soft); font: 11px/1.4 ui-monospace, Consolas, monospace; font-weight: 700; }
.chapter-title { font-size: 17px; font-weight: 700; color: var(--ink-900); }
.chapter-lead { margin: 10px 0 14px; color: var(--ink-500); font-size: 12.5px; }
.chapter-stats { display: flex; gap: 17px; margin-bottom: 12px; color: var(--ink-500); font-size: 11px; }
.chapter-stats strong { margin-right: 3px; color: var(--ink-900); font-size: 15px; }
.chapter-stats .warn { color: var(--amber); }
.md-sec { margin-top: 12px; padding: 13px 16px 14px; background: #f4f6fb; border: 1px solid var(--line); border-left: 3px solid rgba(84, 87, 214, .38); border-radius: 10px; }
.md-sec-head { display: flex; align-items: center; gap: 9px; margin: 0 0 9px; padding-bottom: 0; border-bottom: none; }
.md-sec-no { padding: 2px 7px; border-radius: 5px; color: var(--primary); background: var(--surface); border: 1px solid var(--line-strong); font: 10.5px/1.5 ui-monospace, Consolas, monospace; }
.md-sec-title { font-size: 14px; font-weight: 700; color: var(--ink-900); }
.sec-exclaim { display: inline-flex; align-items: center; justify-content: center; width: 16px; height: 16px; border-radius: 50%; background: var(--amber-soft); color: var(--amber); font-size: 11px; font-weight: 700; cursor: help; }
.gap-badge { padding: 1px 8px; border-radius: 999px; font-size: 10.5px; font-weight: 600; color: var(--red); background: var(--red-soft); }
.md-body { font-size: 14px; line-height: 1.65; color: var(--ink-700); }
.md-p { margin: 8px 0; }
.md-p:first-child { margin-top: 0; }
.md-list { margin: 8px 0; padding-left: 22px; }
.md-list li { margin: 4px 0; }
.md-list li::marker { color: var(--ink-400); }
.md-quote { margin: 10px 0; padding: 11px 15px; border-left: 3px solid var(--primary); background: var(--surface-soft); border-radius: 0 8px 8px 0; font-size: 13.5px; line-height: 1.65; color: var(--ink-600); }
.md-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.md-table th { padding: 9px 12px; text-align: left; font-size: 10.5px; letter-spacing: .06em; text-transform: uppercase; color: var(--ink-400); border-bottom: 1px solid var(--line); }
.md-table td { padding: 9px 12px; border-bottom: 1px solid var(--line); vertical-align: top; }
.md-table tbody tr:last-child td { border-bottom: 0; }
.md-body strong { color: var(--ink-900); }
.md-body code { font-family: ui-monospace, Consolas, monospace; font-size: 12.5px; background: var(--surface-soft); padding: 1px 5px; border-radius: 4px; }
.md-red { color: var(--red); font-weight: 600; }
.md-h { margin: 14px 0 6px; font-size: 14px; font-weight: 600; color: var(--ink-900); }
.md-h:first-child { margin-top: 0; }

.table-card { overflow: hidden; background: var(--surface); border: 1px solid var(--line); border-radius: 11px; box-shadow: var(--shadow); }
/* 小节卡里再套表格卡时去掉阴影 —— 三层阴影叠在一起会显脏。 */
.md-sec .table-card { box-shadow: none; }
.table-scroll { overflow-x: auto; }
/* 「Test 节点执行情况」—— 四列定宽：说明列最宽（跳过原因与缺产物都放那儿），
   其余三列窄一点，整张表在窄屏也不出横向滚动条。 */
.test-node-table { table-layout: fixed; }
.test-node-table th:nth-child(1), .test-node-table td:nth-child(1) { width: 22%; }
.test-node-table th:nth-child(2), .test-node-table td:nth-child(2) { width: 15%; }
.test-node-table th:nth-child(3), .test-node-table td:nth-child(3) { width: 20%; }
.test-node-table th:nth-child(4), .test-node-table td:nth-child(4) { width: 43%; }
.test-node-table td { word-break: break-word; overflow-wrap: anywhere; }
table { width: 100%; border-collapse: collapse; text-align: left; }
th { padding: 11px 16px; color: var(--ink-500); background: var(--surface-soft); border-bottom: 1px solid var(--line); font-size: 10px; font-weight: 600; letter-spacing: .02em; white-space: nowrap; }
td { padding: 14px 16px; border-bottom: 1px solid var(--line); color: var(--ink-700); font-size: 12px; vertical-align: middle; }
tbody tr:last-child td { border-bottom: 0; }
tbody tr:hover { background: #fcfcfe; }
td strong { color: var(--ink-900); font-weight: 600; }
.cell-id { color: var(--primary); font: 11px/1.4 ui-monospace, Consolas, monospace; white-space: nowrap; }
.cell-sub { display: block; margin-top: 3px; color: var(--ink-400); font-size: 10px; }
.path { color: var(--blue); font: 11px/1.55 ui-monospace, SFMono-Regular, Consolas, monospace; overflow-wrap: anywhere; }
.number { font: 12px/1.4 ui-monospace, Consolas, monospace; }
.number.add { color: var(--teal); }
.number.del { color: var(--red); }
.table-footer { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 11px 16px; color: var(--ink-500); background: var(--surface-soft); border-top: 1px solid var(--line); font-size: 10px; }
/* 5.1 / 5.2 的行 class 是 change-row-added / change-row-modified（不带 change-row，
   否则通用分页会把这两张表的行也一起接管）—— 隐藏规则要单列出来。 */
.acceptance-row[hidden], .change-row[hidden], .change-row-added[hidden], .change-row-modified[hidden], .change-row-removed[hidden], .entry-row[hidden], .attention-item[hidden], .dimension-row[hidden], .verification-row[hidden] { display: none; }
.pagination-footer { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px 20px; padding: 12px 16px; color: var(--ink-500); background: var(--surface-soft); border-top: 1px solid var(--line); font-size: 10px; }
.pagination-meta strong { color: var(--ink-700); font-weight: 600; }
.pagination-controls { display: flex; align-items: center; gap: 7px; }
.page-size { display: inline-flex; align-items: center; gap: 5px; margin-right: 5px; white-space: nowrap; }
.page-size select { height: 29px; padding: 3px 22px 3px 8px; border: 1px solid var(--line-strong); border-radius: 6px; color: var(--ink-700); background: var(--surface); font-size: 10px; cursor: pointer; }
.page-button { min-width: 30px; height: 29px; padding: 3px 9px; border: 1px solid var(--line-strong); border-radius: 6px; color: var(--ink-700); background: var(--surface); cursor: pointer; font-size: 10px; }
.page-button:hover:not(:disabled) { color: var(--primary); border-color: #b7b9ec; }
.page-button:disabled { color: var(--ink-400); background: #f1f3f6; cursor: not-allowed; }
.page-indicator { min-width: 62px; color: var(--ink-700); text-align: center; white-space: nowrap; }

.change-groups { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin-bottom: 12px; }
.change-group { padding: 13px 14px; border: 1px solid var(--line); border-radius: 9px; background: var(--surface); }
.change-group strong { display: block; font-size: 18px; line-height: 1.3; }
.change-group span { color: var(--ink-500); font-size: 10px; }

/* ── 图表（inline SVG） ──────────────────────────────────────────────────
   图给分布，明细留给表；同一份数据在页面里是图、在 Markdown 里是表。 */
.chart { margin: 0 0 14px; padding: 14px 16px 10px; border: 1px solid var(--line); border-radius: 11px; background: var(--surface); box-shadow: var(--shadow); }
.chart:last-child { margin-bottom: 0; }
.chart svg { display: block; width: 100%; max-width: 420px; height: auto; overflow: visible; }
.chart-label { fill: var(--ink-700); font-size: 11px; }
.chart-value { fill: var(--ink-900); font-size: 11px; font-weight: 600; }
.chart-note { margin-top: 6px; color: var(--ink-500); font-size: 10.5px; line-height: 1.6; }
/* **只有一项时的降级形态** —— 数字块，不带条（一根满条没有比较对象）。 */
.chart-single { padding: 14px 16px 12px; }
.chart-single-label { color: var(--ink-500); font-size: 11px; }
.chart-single-value { margin-top: 3px; color: var(--ink-900); font-size: 22px; font-weight: 700; line-height: 1.25; }
.chart-single-unit { margin-left: 3px; color: var(--ink-500); font-size: 11px; font-weight: 400; }
.chart-single-blue .chart-single-value { color: var(--blue); }
.chart-single-green .chart-single-value { color: var(--teal); }
.chart-single-amber .chart-single-value { color: var(--amber); }
.chart-single-red .chart-single-value { color: var(--red); }
.chart-single-gray .chart-single-value { color: var(--ink-900); }
.chart-pair { display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 14px; }
.chart-pair .chart { flex: 1 1 260px; margin-bottom: 0; }
.chart-bar { fill: var(--primary); }
.chart-bar-red { fill: var(--red); }
.chart-bar-amber { fill: var(--amber); }
.chart-bar-yellow { fill: #c79a12; }
.chart-bar-blue { fill: var(--blue); }
.chart-bar-green { fill: var(--teal); }
.chart-bar-gray { fill: var(--ink-400); }
.chart-stats { display: flex; flex-wrap: wrap; gap: 10px; margin: 0 0 14px; }
.chart-stat { flex: 1 1 130px; padding: 12px 14px; border: 1px solid var(--line); border-radius: 10px; background: var(--surface); box-shadow: var(--shadow); }
.chart-stat-value { font-size: 22px; font-weight: 700; color: var(--ink-900); line-height: 1.25; }
.chart-stat-unit { margin-left: 3px; color: var(--ink-500); font-size: 11px; }
.chart-stat-label { display: block; margin-top: 2px; color: var(--ink-500); font-size: 10.5px; }
.chart-stat.red .chart-stat-value { color: var(--red); }
.chart-stat.amber .chart-stat-value { color: var(--amber); }
.chart-stat.green .chart-stat-value { color: var(--teal); }
.chart-stat.blue .chart-stat-value { color: var(--blue); }
.entry-card { margin-top: 16px; }
.card-head { display: flex; align-items: center; gap: 10px; padding: 14px 16px; border-bottom: 1px solid var(--line); }
.card-head .panel-title { font-size: 13px; }
.card-sub { color: var(--ink-500); font-size: 10px; }
.route-method { color: var(--primary); font: 10px/1.5 ui-monospace, Consolas, monospace; white-space: nowrap; }
.chain { color: var(--ink-700); font: 11px/1.55 ui-monospace, SFMono-Regular, Consolas, monospace; overflow-wrap: anywhere; }
.chain .arrow { color: var(--ink-400); }
.dim-desc { color: var(--ink-500); font-size: 10px; line-height: 1.6; }
.dim-tag { display: inline-flex; align-items: center; padding: 2px 7px; border-radius: 4px; color: var(--primary); background: var(--primary-soft); font-size: 10px; font-weight: 600; white-space: nowrap; }
.finding-tags { display: flex; align-items: center; gap: 5px; }
.pagination-footer.flush { padding: 12px 0 0; border-top: 0; background: transparent; }

.verification-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; margin-bottom: 16px; }
.verification-card { padding: 16px; background: var(--surface); border: 1px solid var(--line); border-radius: 9px; }
.verification-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.verification-name { display: flex; align-items: center; gap: 8px; font-size: 12px; font-weight: 600; }
.verification-name .icon { width: 15px; height: 15px; color: var(--ink-400); }
.verification-card p { margin: 9px 0 0; color: var(--ink-500); font-size: 10px; line-height: 1.7; }
.evidence { margin-top: 10px; padding-top: 9px; border-top: 1px dashed var(--line); color: var(--ink-400); font: 10px/1.5 ui-monospace, Consolas, monospace; overflow-wrap: anywhere; }
/* 候选证据 —— 折叠起来，不把表格撑爆 */
.evidence-more { margin-top: 6px; color: var(--ink-400); }
.evidence-more summary { cursor: pointer; font: 10px/1.5 ui-monospace, Consolas, monospace; }
.evidence-more ul { margin: 5px 0 0; padding-left: 16px; }
.evidence-more li { margin: 2px 0; font: 10px/1.5 ui-monospace, Consolas, monospace; }

/* ---------- 截图证据：直接出图 + 点开放大 ---------- */
.shot { display: inline-block; margin: 4px 6px 0 0; vertical-align: top; text-decoration: none; }
.shot img { display: block; max-width: 210px; max-height: 150px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface-soft); cursor: zoom-in; object-fit: contain; }
.shot img:hover { border-color: var(--primary); }
.shot-cap { display: block; margin-top: 3px; color: var(--ink-400); font: 10px/1.4 ui-monospace, Consolas, monospace; }
.md-body .shot img { max-width: 260px; max-height: 190px; }
.lightbox { position: fixed; inset: 0; z-index: 9999; display: none; align-items: center; justify-content: center; padding: 28px; background: rgba(10, 12, 20, 0.86); cursor: zoom-out; }
.lightbox.open { display: flex; }
.lightbox img { max-width: 92vw; max-height: 86vh; border-radius: 6px; box-shadow: 0 24px 70px rgba(0, 0, 0, 0.55); background: #fff; }
.lightbox-close { position: absolute; top: 16px; right: 22px; width: 34px; height: 34px; border: 1px solid rgba(255, 255, 255, 0.35); border-radius: 50%; color: #fff; background: rgba(255, 255, 255, 0.1); font-size: 18px; line-height: 1; cursor: pointer; }
.lightbox-cap { position: absolute; bottom: 16px; left: 0; right: 0; color: rgba(255, 255, 255, 0.75); font-size: 11px; text-align: center; }
@media print { .lightbox { display: none !important; } .shot img { max-width: 160px; max-height: 120px; } }

/* ---------- 0.6 浏览器端到端用例清单 ---------- */
.browser-cases { display: grid; gap: 12px; }
.browser-case { padding: 12px 14px; border: 1px solid var(--line); border-radius: 10px; background: var(--surface); }
.browser-case-head { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.browser-case-no { min-width: 20px; padding: 1px 6px; border-radius: 5px; color: var(--primary); background: var(--surface-soft); border: 1px solid var(--line-strong); font: 10.5px/1.5 ui-monospace, Consolas, monospace; text-align: center; }
.browser-case-name { font-weight: 600; color: var(--ink-900); font-size: 13px; }
.browser-case-meta { display: flex; align-items: baseline; gap: 8px; margin-top: 5px; }
.browser-case-meta .cell-sub { margin-top: 0; flex: 0 0 auto; min-width: 76px; }
.browser-case-meta .cell-main { color: var(--ink-700); font-size: 12.5px; }
.browser-case-shot { margin-top: 9px; }
.browser-case-shot .shot img { max-width: 340px; max-height: 240px; }

/* ---------- 执行明细 / 前置自检 / 版本回归测试 / 证据中心 ---------- */
.report-state { display: inline-flex; align-items: center; gap: 6px; padding: 4px 9px; border: 1px solid var(--line); border-radius: 999px; color: var(--ink-500); background: var(--surface); font-size: 10px; white-space: nowrap; }
.report-state::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: var(--ink-400); }
.report-state.live { color: var(--teal); border-color: #bfe5dc; background: var(--teal-soft); }
.report-state.live::before { background: var(--teal); }
.report-state.stale { color: var(--red); border-color: #f0c2c7; background: var(--red-soft); }
.report-state.stale::before { background: var(--red); }
.report-stale { display: none; align-items: center; justify-content: space-between; gap: 16px; margin: 18px 38px 0; padding: 11px 14px; border: 1px solid #f0c2c7; border-radius: 9px; color: var(--red); background: var(--red-soft); font-size: 12px; }
.report-stale.visible { display: flex; }
.insight-panel { margin-top: 16px; border: 1px solid var(--line); border-radius: 11px; background: var(--surface); overflow: hidden; }
.insight-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; padding: 14px 16px; border-bottom: 1px solid var(--line); }
.insight-head h4 { margin: 0; font-size: 13px; }
.insight-body { padding: 14px 16px; }
.insight-stats { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-bottom: 14px; }
.insight-stat { padding: 11px 13px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface-soft); }
.insight-stat strong { display: block; color: var(--ink-900); font-size: 19px; line-height: 1.3; }
.insight-stat span { color: var(--ink-500); font-size: 10px; }
.phase-list, .log-list, .check-list, .case-list, .ab-list, .evidence-list { display: grid; gap: 8px; }
.phase-row { display: grid; grid-template-columns: 110px minmax(0, 1fr) 92px; align-items: center; gap: 10px; font-size: 11px; }
.bar-track { height: 7px; border-radius: 999px; background: var(--surface-soft); overflow: hidden; }
.bar-fill { display: block; height: 100%; border-radius: inherit; background: var(--primary); }
.log-item, .case-row, .ab-row, .evidence-row { border: 1px solid var(--line); border-radius: 8px; background: var(--surface); }
.log-item > summary, .case-row > summary, .ab-row > summary, .evidence-row > summary { display: flex; align-items: center; gap: 10px; padding: 10px 12px; cursor: pointer; list-style: none; }
.log-item > summary::-webkit-details-marker, .case-row > summary::-webkit-details-marker, .ab-row > summary::-webkit-details-marker, .evidence-row > summary::-webkit-details-marker { display: none; }
.log-main, .case-main, .ab-main, .evidence-main { flex: 1 1 auto; min-width: 0; }
.log-main strong, .case-main strong, .ab-main strong, .evidence-main strong { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 11.5px; }
.log-sub, .case-sub, .ab-sub, .evidence-sub { display: block; margin-top: 2px; color: var(--ink-500); font-size: 10px; overflow-wrap: anywhere; }
.log-detail, .case-detail, .ab-detail, .evidence-detail { padding: 0 12px 12px; border-top: 1px dashed var(--line); }
.log-detail pre, .case-detail pre, .evidence-preview pre { max-height: 360px; margin: 10px 0 0; padding: 12px; border-radius: 7px; color: #dbe2f1; background: var(--navy-950); font: 10.5px/1.6 ui-monospace, Consolas, monospace; white-space: pre-wrap; overflow-wrap: anywhere; overflow: auto; }
.check-card { padding: 12px; border: 1px solid var(--line); border-radius: 8px; }
.check-card h5 { margin: 0 0 8px; font-size: 12px; }
.problem { padding: 8px 10px; border-left: 3px solid var(--amber); background: var(--amber-soft); color: var(--ink-700); font-size: 11px; }
.problem.error { border-left-color: var(--red); background: var(--red-soft); }
.problem.note { border-left-color: var(--blue); background: var(--blue-soft); }
.check-meta { margin-left: auto; color: var(--ink-400); font-size: 10px; }
.case-row[hidden], .ab-row[hidden], .evidence-row[hidden], .log-item[hidden] { display: none; }
.diff-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 10px; }
.diff-cell { padding: 10px; border: 1px solid var(--line); border-radius: 7px; background: var(--surface-soft); }
.diff-cell span { display: block; margin-bottom: 4px; color: var(--ink-500); font-size: 10px; }
.diff-cell pre { margin: 0; font: 10.5px/1.55 ui-monospace, Consolas, monospace; white-space: pre-wrap; overflow-wrap: anywhere; }
.latency-row { display: grid; grid-template-columns: 44px minmax(0, 1fr) 70px; align-items: center; gap: 8px; margin-top: 6px; font-size: 10px; }
.latency-bars { display: flex; gap: 3px; align-items: center; min-height: 12px; }
.latency-bar { width: 12px; height: 9px; border-radius: 2px; background: var(--blue); }
.latency-bar.new { background: var(--primary); }
.evidence-actions { display: flex; gap: 6px; flex-wrap: wrap; }
.evidence-actions .button { min-height: 28px; padding: 3px 8px; font-size: 10px; }
.evidence-preview { margin-top: 10px; }
.evidence-preview summary { color: var(--primary); cursor: pointer; font-size: 11px; }
.evidence-thumb { max-width: 180px; max-height: 120px; margin-top: 10px; border: 1px solid var(--line); border-radius: 7px; }
@media (max-width: 700px) {
  .report-stale { margin-left: 18px; margin-right: 18px; align-items: flex-start; flex-direction: column; }
  .insight-stats { grid-template-columns: 1fr; }
  .phase-row { grid-template-columns: 86px minmax(0, 1fr) 76px; }
  .diff-grid { grid-template-columns: 1fr; }
  .report-state { display: none; }
}
@media print {
  .report-state, .report-stale, .evidence-actions, .filter-button, .empty-state { display: none !important; }
  .insight-panel, .log-item, .case-row, .ab-row, .evidence-row { break-inside: avoid; }
  .case-row[hidden], .ab-row[hidden], .evidence-row[hidden], .log-item[hidden] { display: block !important; }
}

.issues-panel { padding: 0; overflow: hidden; }
.issue-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 14px; padding: 14px 16px; border-bottom: 1px solid var(--line); }
/* 0.3 的筛选条在带内边距的 .panel 里 —— 沿用按钮样式，但去掉 6.3 那套外框留白 */
.attention-toolbar { margin: -6px 0 13px; padding: 0; border-bottom: 0; }
.filter-group { display: flex; flex-wrap: wrap; gap: 5px; }
.filter-button { padding: 5px 10px; border: 0; border-radius: 5px; color: var(--ink-500); background: transparent; cursor: pointer; font-size: 11px; }
.filter-button:hover { background: var(--surface-soft); }
.filter-button.active { color: var(--primary); background: var(--primary-soft); font-weight: 600; }
.search { position: relative; }
.search .icon { position: absolute; left: 10px; top: 50%; width: 14px; height: 14px; color: var(--ink-400); transform: translateY(-50%); }
.search input { width: 220px; height: 32px; padding: 5px 10px 5px 31px; border: 1px solid var(--line); border-radius: 6px; color: var(--ink-900); background: var(--surface-soft); font-size: 11px; }
.search input::placeholder { color: var(--ink-400); }
.finding { border-bottom: 1px solid var(--line); }
.finding:last-child { border-bottom: 0; }
.finding[hidden] { display: none; }
.finding summary { display: grid; grid-template-columns: auto minmax(0,1fr) auto; align-items: center; gap: 12px; padding: 15px 17px; cursor: pointer; list-style: none; }
.finding summary::-webkit-details-marker { display: none; }
.finding summary:hover { background: #fcfcfe; }
.finding-title { min-width: 0; }
.finding-title strong { display: block; font-size: 12px; font-weight: 600; }
.finding-title span { display: block; margin-top: 3px; color: var(--ink-500); font-size: 10px; }
.chevron { width: 15px; height: 15px; color: var(--ink-400); transition: transform .18s; }
.finding[open] .chevron { transform: rotate(180deg); }
.finding-detail { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin: 0 17px 16px 46px; padding: 14px; border-radius: 8px; background: var(--surface-soft); }
.finding-detail h4 { margin: 0 0 4px; color: var(--ink-500); font-size: 10px; font-weight: 600; }
.finding-detail p { margin: 0; color: var(--ink-700); font-size: 11px; }
.empty-state { display: none; padding: 32px; color: var(--ink-500); text-align: center; font-size: 12px; }
.empty-state.visible { display: block; }

.report-footer { display: flex; align-items: center; justify-content: space-between; gap: 20px; margin-top: 48px; padding-top: 18px; border-top: 1px solid var(--line-strong); color: var(--ink-400); font-size: 10px; }
.report-footer p { margin: 0; }
.back-top { display: inline-flex; align-items: center; gap: 5px; color: var(--ink-500); text-decoration: none; }
.back-top:hover { color: var(--primary); }
.back-top .icon { width: 13px; height: 13px; }
.backdrop { display: none; }

@media (max-width: 1180px) {
  :root { --sidebar: 218px; }
  .main, .topbar { padding-left: 26px; padding-right: 26px; }
  .metric { padding: 16px; }
  .overview-grid { grid-template-columns: 1fr; }
  .verification-grid { grid-template-columns: repeat(2, 1fr); }
}
@media (max-width: 860px) {
  :root { --sidebar: 248px; }
  .sidebar { transform: translateX(-100%); transition: transform .22s ease; }
  body.sidebar-open { overflow: hidden; }
  body.sidebar-open .sidebar { transform: translateX(0); }
  .backdrop { position: fixed; inset: 0; z-index: 25; background: rgba(11,18,32,.5); }
  body.sidebar-open .backdrop { display: block; }
  .workspace { margin-left: 0; }
  .menu-button { display: inline-flex; }
  .topbar { height: 58px; padding: 0 18px; }
  .breadcrumb span, .breadcrumb .divider { display: none; }
  .main { padding: 22px 18px 55px; }
  .metric-grid { grid-template-columns: repeat(2, 1fr); }
  .section-heading { align-items: flex-start; }
  .section-stats { padding-top: 5px; }
  .change-groups { grid-template-columns: repeat(2, 1fr); }
  .issue-toolbar { align-items: flex-start; flex-direction: column; }
  .search, .search input { width: 100%; }
}
@media (max-width: 700px) {
  .hero-head { flex-direction: column; gap: 15px; }
  .chapter { padding: 15px 14px 14px; }
  .md-sec { padding: 11px 12px 12px; }
}
@media (max-width: 560px) {
  .top-actions .button span { display: none; }
  .top-actions .button { width: 35px; padding: 0; }
  .hero-head { flex-direction: column; gap: 15px; }
  .hero-meta { display: grid; gap: 8px; }
  .metric-grid { gap: 9px; }
  .metric { padding: 14px; }
  .metric-value { font-size: 22px; }
  .metric-detail { white-space: normal; }
  .panel { padding: 17px; }
  .section { margin-top: 38px; }
  .section-heading { display: block; }
  .section-stats { margin: 12px 0 0 31px; }
  .verification-grid { grid-template-columns: 1fr; }
  .finding summary { grid-template-columns: auto minmax(0,1fr); }
  .finding summary .chevron { display: none; }
  .finding-detail { grid-template-columns: 1fr; margin-left: 17px; }
  .report-footer { align-items: flex-start; flex-direction: column; }
}
@media print {
  :root { --canvas: #fff; }
  .sidebar, .topbar, .issue-toolbar, .back-top, .text-link, .backdrop, .empty-state { display: none !important; }
  .workspace { margin: 0; }
  .main { width: 100%; padding: 0; }
  .hero { box-shadow: none; break-inside: avoid; }
  .panel, .metric, .table-card { box-shadow: none; break-inside: avoid; }
  .section { margin-top: 28px; break-inside: auto; }
  /* 章可以跨页（整章很长，硬avoid 会空一页），但章内的小节尽量不拆开。 */
  .chapter { box-shadow: none; break-inside: auto; }
  .md-sec { break-inside: avoid; }
  /* 打印时浅底常常不输出 —— 靠边框与竖条保住层次，别让小节糊成一片。 */
  .chapter { border-color: var(--line-strong); background: #fff; }
  .md-sec { background: #fff; border-color: var(--line-strong); border-left: 3px solid var(--primary); }
  .part-head { border-left-color: var(--primary); }  .acceptance-row[hidden], .change-row[hidden], .change-row-added[hidden], .change-row-modified[hidden], .change-row-removed[hidden], .entry-row[hidden], .attention-item[hidden], .dimension-row[hidden], .verification-row[hidden] { display: table-row; }
  .attention-item[hidden] { display: grid; }
  .pagination-controls { display: none; }
  .finding[hidden] { display: block; }
  .finding > * { display: block; }
  .finding-detail { display: grid; }
  a { text-decoration: none; }
}
"""

# 图标（SVG symbol）—— 页面里用 ``<use href="#i-xxx">`` 引用
_ICONS = [
    ("i-grid", '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>'),
    ("i-check", '<circle cx="12" cy="12" r="9"/><path d="m8 12 2.5 2.5L16 9"/>'),
    ("i-file", '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9Z"/><path d="M14 3v6h6M8 13h8M8 17h5"/>'),
    ("i-code", '<path d="m8 8-4 4 4 4M16 8l4 4-4 4M14 4l-4 16"/>'),
    ("i-shield", '<path d="M12 3 4 6v5c0 5 3.4 8.6 8 10 4.6-1.4 8-5 8-10V6l-8-3Z"/><path d="m8.5 12 2.2 2.2 4.8-5"/>'),
    ("i-alert", '<path d="M10.3 4.1 2.8 17a2 2 0 0 0 1.7 3h15a2 2 0 0 0 1.7-3L13.7 4.1a2 2 0 0 0-3.4 0Z"/><path d="M12 9v4M12 17h.01"/>'),
    ("i-flow", '<rect x="3" y="3" width="6" height="6" rx="2"/><rect x="15" y="15" width="6" height="6" rx="2"/><path d="M9 6h5a4 4 0 0 1 4 4v5M15 12l3 3 3-3"/>'),
    ("i-print", '<path d="M6 9V3h12v6M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><path d="M6 14h12v7H6z"/>'),
    ("i-expand", '<path d="M8 3H3v5M16 3h5v5M8 21H3v-5M16 21h5v-5"/>'),
    ("i-menu", '<path d="M4 6h16M4 12h16M4 18h16"/>'),
    ("i-git", '<circle cx="6" cy="5" r="2"/><circle cx="18" cy="19" r="2"/><circle cx="6" cy="19" r="2"/><path d="M6 7v10M8 5h4a4 4 0 0 1 4 4v8"/>'),
    ("i-clock", '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'),
    ("i-target", '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/>'),
    ("i-arrow", '<path d="M5 12h14M14 7l5 5-5 5"/>'),
    ("i-up", '<path d="m6 14 6-6 6 6"/>'),
    ("i-chevron", '<path d="m6 9 6 6 6-6"/>'),
    ("i-search", '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>'),
    ("i-route", '<circle cx="6" cy="18" r="3"/><circle cx="18" cy="6" r="3"/><path d="M8.5 16.5 15.5 7.5M6 15V9a3 3 0 0 1 3-3h3"/>'),
    ("i-test", '<path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.8 3h10.4a2 2 0 0 0 1.8-3l-5-9V3"/><path d="M7 15h10"/>'),
    ("i-user", '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>'),
    ("i-download", '<path d="M12 3v12M7 11l5 5 5-5M4 20h16"/>'),
]


def _icon(name):
    """一个图标（``<svg class="icon"><use href="#i-xxx"/></svg>``）。"""
    return ('<svg class="icon"><use href="#%s"/></svg>' % _escape(name))


def _escape(text):
    return (to_text(text)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&#39;"))


def _int(value):
    """安全取整数 —— 取不到就是 0（页面里不写会抛异常的 int()）。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _tag(tone, text):
    """标签（颜色由 tone 定）。"""
    return '<span class="tag %s">%s</span>' % (_escape(tone), _escape(text))


def _icon_block():
    parts = ['<svg width="0" height="0" style="position:absolute" aria-hidden="true">']
    for name, body in _ICONS:
        parts.append('<symbol id="%s" viewBox="0 0 24 24">%s</symbol>' % (name, body))
    parts.append("</svg>")
    return "\n".join(parts)


# ── 页面片段 ─────────────────────────────────────────────────────────────


def _anchor(no):
    """章号 → 页面锚点（``CH 00`` → ``ch-00``）。"""
    return (no or "").strip().lower().replace(" ", "-")


def _sidebar(view):
    """侧栏 —— **树形目录**（篇是父节点，章是子节点，父节点可收起 / 展开）。

    * **默认第一个篇展开，其余篇收起** —— 侧栏一眼能看完，不用滚。
    * 章条目**不写 "CH xx"** —— 树上本来就有层级，再挂一遍编号是噪音。
    """
    parts = ['<aside class="sidebar" aria-label="报告目录">']
    parts.append('<div class="side-label">REPORT CONTENTS</div>')
    parts.append('<nav class="side-nav">')
    for index, part in enumerate(view.get("outline") or []):
        chapters = part.get("chapters") or []
        part_id = "side-%s" % _anchor(part.get("no"))
        opened = (index == 0)
        parts.append('<div class="side-part" data-part="%s" data-open="%s">'
                     % (_escape(part.get("no") or ""), "true" if opened else "false"))
        parts.append('<button type="button" class="side-part-btn" aria-expanded="%s" '
                     'aria-controls="%s">'
                     '<span class="side-part-caret">%s</span>'
                     '<span class="side-part-no">%s</span>'
                     '<span class="side-part-title">%s</span>'
                     '<span class="side-part-meta">%d 章</span></button>'
                     % ("true" if opened else "false", part_id, _icon("i-chevron"),
                        _escape(part.get("no") or ""),
                        _escape(part.get("title") or ""), len(chapters)))
        parts.append('<div class="side-part-children" id="%s">' % part_id)
        for chapter in chapters:
            count = chapter.get("count") or 0
            badge = ""
            if count:
                label = chapter.get("countLabel") or "项"
                badge = ('<span class="nav-count" title="%s">%s %d</span>'
                         % (_escape(label), _escape(label), count))
            parts.append('<a href="#%s" class="side-ch">'
                         '<span class="side-ch-title">%s</span>%s</a>'
                         % (_anchor(chapter.get("no")),
                            _escape(chapter.get("title") or ""), badge))
        parts.append("</div>")
        parts.append("</div>")
    parts.append("</nav>")
    parts.append("</aside>")
    parts.append('<div class="backdrop" id="backdrop"></div>')
    return "\n".join(parts)


def _topbar(feature_id):
    parts = ['<header class="topbar">']
    parts.append('<div style="display:flex;align-items:center;gap:12px;min-width:0">')
    parts.append('<button class="button menu-button" id="menuButton" aria-label="打开报告目录">'
                 + _icon("i-menu") + "</button>")
    parts.append('<div class="breadcrumb"><span>AI 编码交付</span><span class="divider">/</span>'
                 "<strong>%s</strong></div></div>" % _escape(feature_id or "—"))
    parts.append('<div class="top-actions">')
    parts.append('<span class="report-state" id="reportState" role="status">静态快照</span>')
    parts.append('<button class="button" id="downloadButton" title="把当前页面显示的内容导出成 Markdown">'
                 + _icon("i-download") + "<span>下载 Markdown</span></button>")
    parts.append('<button class="button" id="expandButton">' + _icon("i-expand")
                 + "<span>展开明细</span></button>")
    parts.append('<button class="button primary" id="printButton">' + _icon("i-print")
                 + "<span>打印 / 导出</span></button>")
    parts.append("</div></header>")
    return "\n".join(parts)


def _hero_block(hero, show_summary=False):
    parts = ['<div class="hero">']
    parts.append('<div class="hero-head">')
    parts.append('<div class="eyebrow">Delivery overview / 交付总览</div>')
    parts.append("</div>")
    rows = [{"label": "特性名称", "value": hero.get("title") or ""}]
    rows.extend(hero.get("facts") or [])
    parts.append('<div class="table-scroll"><table>')
    parts.append("<thead><tr><th>项目</th><th>内容</th></tr></thead><tbody>")
    for row in rows:
        parts.append("<tr><td><strong>%s</strong></td><td>%s</td></tr>"
                     % (_escape(row.get("label") or ""),
                        _escape(row.get("value") or "")))
    parts.append("</tbody></table></div>")
    summary = hero.get("summary") or []
    if show_summary and summary:
        parts.append('<div class="hero-summary">')
        for paragraph in summary:
            parts.append("<p>%s</p>" % _escape(paragraph))
        parts.append("</div>")
    parts.append('<div class="hero-meta">')
    for item in hero.get("meta") or []:
        parts.append("<span>%s%s</span>" % (_icon(item.get("icon") or "i-clock"),
                                           _escape(item.get("text") or "")))
    parts.append("</div>")
    parts.append("</div>")
    return "\n".join(parts)


def _metric_grid(view):
    """四张关键数据卡 —— **数字可点**，点一下跳到对应的章/节。

    卡片给的是结论，读者往往要往下翻到对应的清单看明细；
    数字本身就是入口（跳到 CH 05 / 2.1 / 0.4 / 0.3）——
    没有跳转目标时按原样渲染，不留半个链接。
    """
    parts = ['<div class="metric-grid" aria-label="交付关键数据">']
    for metric in view.get("metrics") or []:
        tone = metric.get("tone") or "primary"
        parts.append('<article class="metric">')
        parts.append('<div class="metric-top"><span>%s</span><span class="metric-icon %s">%s</span></div>'
                     % (_escape(metric.get("label") or ""), _escape(tone),
                        _icon(metric.get("icon") or "i-grid")))
        jump = metric.get("jump") or {}
        target = _escape(jump.get("target") or "")
        value = _escape(metric.get("value") or "—")
        unit = _escape(metric.get("unit") or "")
        if target:
            parts.append('<div class="metric-value">'
                         '<a class="metric-link" href="#%s" title="跳到 %s">%s<small>%s</small></a>'
                         '<span class="metric-jump">→ %s</span></div>'
                         % (target, _escape(jump.get("label") or ""), value, unit,
                            _escape(jump.get("hint") or "")))
        else:
            parts.append('<div class="metric-value">%s<small>%s</small></div>'
                         % (value, unit))
        parts.append('<div class="metric-detail">%s</div>'
                     % _escape(metric.get("detail") or ""))
        parts.append("</article>")
    parts.append("</div>")
    return "\n".join(parts)


# 0.3 的筛选档位 —— 红线违反并进「高优先级」（都是马上动手的事）
ATTENTION_GROUPS = (("critical", "严重"), ("high", "高优先级"), ("other", "其余"))


def _attention_panel(view):
    """「阻断及风险关注问题」 —— 清单 + 按优先级档位筛 + 分页。

    清单里混着代码问题与"要补 / 要拍板"的事项，读者点进来的目的不一样 ——
    筛掉不相干的那一档，才不用一页一页翻着找。
    """
    items = view.get("attention") or []
    parts = ['<article class="panel">']
    parts.append('<div class="panel-head"><h2 class="panel-title">%s阻断及风险关注问题</h2>'
                 '<a class="text-link" href="#ch-06">查看全部问题%s</a></div>'
                 % (_icon("i-alert"), _icon("i-arrow")))
    if items:
        parts.append('<div class="issue-toolbar attention-toolbar" id="attentionFilter">'
                     '<div class="attention-filters">'
                     '<div class="filter-group" aria-label="按优先级档位筛选">')
        parts.append('<button class="filter-button active" data-filter="all">全部 %d</button>'
                     % len(items))
        for key, label in ATTENTION_GROUPS:
            count = len([item for item in items if item.get("group") == key])
            parts.append('<button class="filter-button" data-filter="%s">%s %d</button>'
                         % (key, label, count))
        chapter_counts = {}
        for item in items:
            chapter_no = item.get("chapterNo") or "CH 00"
            chapter_counts[chapter_no] = chapter_counts.get(chapter_no, 0) + 1
        parts.append('</div><label class="chapter-filter">出自章节'
                     '<select id="attentionChapterFilter" aria-label="按出自章节筛选">'
                     '<option value="all">全部章节</option>')
        for chapter in outline.CHAPTERS:
            chapter_no = chapter.get("no") or ""
            if chapter_no not in chapter_counts:
                continue
            parts.append('<option value="%s">%s %s（%d）</option>'
                         % (_anchor(chapter_no), _escape(chapter_no),
                            _escape(chapter.get("title") or ""), chapter_counts[chapter_no]))
        parts.append('</select></label></div></div>')
    parts.append('<div class="attention-list">')
    if not items:
        parts.append('<div class="attention-item"><span class="attention-no">—</span>'
                     "<span><strong>没有需要你处理的事项</strong>"
                     "<p>本次未检出严重 / 高问题，也没有待确认事项</p></span></div>")
    for index, item in enumerate(items):
        number = "%02d" % (index + 1)
        title = _escape(item.get("title") or "")
        desc = _escape(item.get("desc") or "")
        tag = _tag(item.get("tone") or "gray", item.get("tag") or "")
        urgent = " urgent" if item.get("urgent") else ""
        group = _escape(item.get("group") or "other")
        chapter = _anchor(item.get("chapterNo") or "CH 00")
        tags = ('<span class="attention-tags">%s%s</span>'
                % (tag, _tag("gray", item.get("chapterNo") or "CH 00")))
        finding_index = item.get("findingIndex")
        if finding_index is not None:
            parts.append(
                '<a class="attention-item%s" data-group="%s" data-chapter="%s" '
                'href="#issue-%s" data-issue="%s">'
                '<span class="attention-no">%s</span>'
                "<span><strong>%s</strong><p>%s</p></span>%s</a>"
                % (urgent, group, chapter, finding_index, finding_index, number,
                   title, desc, tags))
        else:
            parts.append(
                '<div class="attention-item%s" data-group="%s" data-chapter="%s">'
                '<span class="attention-no">%s</span>'
                "<span><strong>%s</strong><p>%s</p></span>%s</div>"
                % (urgent, group, chapter, number, title, desc, tags))
    parts.append("</div>")
    parts.append('<div class="empty-state" id="attentionEmpty">没有符合当前筛选条件的事项</div>')
    parts.append(_pagination_footer(
        "attention", len(items),
        ("共 <strong id=\"attentionTotal\">%d</strong> 条 · 当前显示 "
         "<strong id=\"attentionRangeStart\">1</strong>–<strong id=\"attentionRangeEnd\">0</strong> 条")
        % len(items),
        [3, 10, 20], 3, "阻断及风险关注问题"))
    parts.append("</article>")
    return "\n".join(parts)


def _pagination_footer(key, total, meta_template, sizes, default_size, label):
    """分页条 —— meta_template 里有 ``%d`` 之外的占位由 JS 填。"""
    options = "".join(
        '<option value="%d"%s>%d 条</option>'
        % (size, " selected" if size == default_size else "", size)
        for size in sizes)
    return (
        '<div class="pagination-footer flush">'
        '<div class="pagination-meta">%s</div>'
        '<div class="pagination-controls" aria-label="%s分页">'
        '<label class="page-size">每页<select id="%sPageSize" aria-label="%s每页显示条数">%s</select></label>'
        '<button class="page-button" id="%sPrev" aria-label="%s上一页">上一页</button>'
        '<span class="page-indicator" id="%sIndicator">1 / 1 页</span>'
        '<button class="page-button" id="%sNext" aria-label="%s下一页">下一页</button>'
        "</div></div>"
        % (meta_template, _escape(label), _escape(key), _escape(label), options,
           _escape(key), _escape(label), _escape(key), _escape(key), _escape(label))
    )



def _feature_dir(view):
    """feature 目录 —— 页面要把截图证据直接内嵌出来，得知道图在哪。"""
    if not isinstance(view, dict):
        return ""
    return to_text(view.get("featureDir") or "")


def _md_inline(text, feature_dir=""):
    """行内标记 —— 加粗、行内代码、跳转链接、**图片**。

    **红色标记也在这里转** —— 交付模型用 ``{{red}}…{{/red}}`` 标"要人拿主意"，
    落盘的 Markdown 会剥掉它，页面上则渲染成红色文字。

    **图片内联** —— Markdown 图片语法（``![说明](路径)``）渲染成可点击的缩略图，
    点了能放大（灯箱在页脚那段脚本里）。**文件不在就不渲染**，
    宁可留成文字，也不要一个裂图。
    """
    out = _escape(text)
    # 红色标记 → 红色文字；**成对才转**，不成对就剥掉（避免标签失衡撑坏页面）。
    if out.count("{{red}}") == out.count("{{/red}}") and "{{red}}" in out:
        out = out.replace("{{red}}", '<span class="md-red">')
        out = out.replace("{{/red}}", "</span>")
    else:
        out = out.replace("{{red}}", "").replace("{{/red}}", "")
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"`([^`]+?)`", r"<code>\1</code>", out)
    out = _render_jumps(out)
    out = _render_images(out, feature_dir)
    return out


def _render_images(text, feature_dir=""):
    """Markdown 图片语法 → 可点击的缩略图（文件不在就还原成文字）。"""
    if not feature_dir or "![" not in text:
        return text
    try:
        from . import shots
        return shots.md_image_html(text, feature_dir)
    except Exception:
        return text


def _shot_html(text, feature_dir=""):
    """证据文字里的**图片引用** → 直接内嵌的缩略图（页面上的大图）。"""
    value = _escape(text)
    if not feature_dir:
        return value
    try:
        from . import shots
        return shots.inline_shots(value, feature_dir)
    except Exception:
        return value


def _jump_href(key):
    """跳转键 → 页面锚点（``sec:6.3`` → ``#sec-6-3``；``issue:2`` → ``#issue-2``）。"""
    key = to_text(key)
    if key.startswith("sec:"):
        return "#" + _sec_anchor(key[4:].strip()), ""
    if key.startswith("issue:"):
        number = key[6:].strip()
        return "#issue-%s" % number, ' data-issue="%s"' % number
    return "", ""


def _render_jumps(text):
    """``[文字](jump:key)`` → 页面上的锚点链接。

    **页面上才带链接** —— 落盘的 Markdown 与 JSON 里没有页面可跳，
    那边由 ``strip_jumps`` 还原成纯文字。
    """
    def _replace(match):
        label, key = match.group(1), match.group(2)
        href, extra = _jump_href(key)
        if not href:
            return label
        return '<a class="md-link" href="%s"%s>%s</a>' % (href, extra, label)

    return re.sub(r"\[([^\]]+)\]\(jump:([^)]*)\)", _replace, text)


def _split_row(line):
    """一行 Markdown 表格 → 各格的文字。"""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in text.split("|")]


def _is_table_sep(line):
    """是不是表格的分隔行（``| --- | --- |``）。"""
    text = line.strip()
    if not text.startswith("|"):
        return False
    cells = _split_row(text)
    if not cells:
        return False
    for cell in cells:
        if not re.match(r"^:?-{2,}:?$", cell.strip()):
            return False
    return True


def _md_table(header, rows, feature_dir=""):
    """Markdown 表格 → HTML 表格。

    **外面套一层卡片** —— 否则 Markdown 表格是"裸"的，跟页面里其他
    富组件表格（都带边框、圆角、阴影）不是一个观感，看着像没上样式。
    """
    parts = ['<div class="table-card"><div class="table-scroll">'
             '<table class="md-table"><thead><tr>']
    for cell in header:
        parts.append("<th>%s</th>" % _md_inline(cell, feature_dir))
    parts.append("</tr></thead><tbody>")
    for row in rows:
        parts.append("<tr>")
        for cell in row:
            parts.append("<td>%s</td>" % _md_inline(cell, feature_dir))
        parts.append("</tr>")
    parts.append("</tbody></table></div></div>")
    return "".join(parts)


def _md_to_html(text, feature_dir=""):
    """Markdown → HTML（表格、加粗、列表、引用）。

    **刻意做得很浅** —— 报告正文是给人读的，不是文档引擎；
    不引入解析器，免得多一份依赖、多一处能出错的解析。
    """
    lines = (text or "").split("\n")
    out = []
    index = 0
    total = len(lines)
    while index < total:
        line = lines[index].strip()
        if not line:
            index += 1
            continue
        # 表格 —— 表头 + 分隔行 + 数据行
        if line.startswith("|") and index + 1 < total and _is_table_sep(lines[index + 1]):
            header = _split_row(line)
            index += 2
            rows = []
            while index < total and lines[index].strip().startswith("|"):
                rows.append(_split_row(lines[index]))
                index += 1
            out.append(_md_table(header, rows, feature_dir))
            continue
        # 引用
        if line.startswith(">"):
            quote = []
            while index < total and lines[index].strip().startswith(">"):
                quote.append(lines[index].strip().lstrip(">").strip())
                index += 1
            out.append('<blockquote class="md-quote">%s</blockquote>'
                       % "".join(_md_inline(item, feature_dir) for item in quote))
            continue
        # 列表
        if line.startswith("- ") or line.startswith("* "):
            items = []
            while index < total and (lines[index].strip().startswith("- ")
                                     or lines[index].strip().startswith("* ")):
                items.append(lines[index].strip()[2:])
                index += 1
            out.append('<ul class="md-list">%s</ul>'
                       % "".join("<li>%s</li>" % _md_inline(item, feature_dir) for item in items))
            continue
        # 标题
        if line.startswith("#"):
            level = min(len(line) - len(line.lstrip("#")), 6)
            out.append('<h%d class="md-h">%s</h%d>'
                       % (level, _md_inline(line.lstrip("#").strip(), feature_dir), level))
            index += 1
            continue
        # 段落
        para = []
        while index < total:
            probe = lines[index].strip()
            if not probe or probe.startswith(("|", ">", "- ", "* ", "#")):
                break
            para.append(probe)
            index += 1
        if para:
            out.append('<p class="md-p">%s</p>'
                       % "".join(_md_inline(item, feature_dir) for item in para))
    return "\n".join(out)


def _stages_panel(view):
    """「各阶段总结」 —— 每一节的结论、要点与正文。"""
    stages = view.get("stages") or []
    parts = ['<article class="panel">']
    parts.append('<div class="panel-head"><h2 class="panel-title">%s各阶段总结</h2>'
                 '<span class="text-link">每个节点的结论与要点</span></div>'
                 % _icon("i-doc"))
    if not stages:
        parts.append('<p class="coverage-note">本次流程没有记录到阶段总结。</p>')
        parts.append("</article>")
        return "\n".join(parts)
    parts.append('<div class="stage-list">')
    for stage in stages:
        parts.append('<details class="stage">')
        parts.append("<summary>")
        parts.append('<span class="stage-label">%s</span>'
                     % _escape(stage.get("label") or ""))
        parts.append('<span class="stage-headline">%s</span>'
                     % _escape(stage.get("headline") or ""))
        parts.append("</summary>")
        points = stage.get("keyPoints") or []
        if points:
            parts.append('<ul class="stage-points">')
            for point in points:
                parts.append("<li>%s</li>" % _escape(point))
            parts.append("</ul>")
        body = stage.get("markdown") or ""
        if body:
            parts.append('<div class="stage-body">%s</div>' % _md_to_html(body, _feature_dir(view)))
        artifacts = stage.get("artifacts") or []
        if artifacts:
            parts.append('<p class="stage-meta">产物：%s</p>'
                         % _escape("、".join(artifacts)))
        meta = []
        if stage.get("storedAt"):
            meta.append("入库于 %s" % stage.get("storedAt"))
        if stage.get("gitHead"):
            meta.append("对应代码版本 %s" % stage.get("gitHead"))
        if meta:
            parts.append('<p class="stage-meta">%s</p>' % _escape("；".join(meta)))
        parts.append("</details>")
    parts.append("</div>")
    parts.append("</article>")
    return "\n".join(parts)


def _test_nodes_panel(view):
    """「Test 节点执行情况」—— 五个 Test 节点逐个说清楚。

    **每行三段**：
    - **本轮口径** —— 启用 / 跳过（跳过带原因）；
    - **实际执行** —— 已执行并有结论 / 已执行但没交总结 / 未执行 / 已跳过；
    - **结论** —— 该节点交上来的那句话（有就显示，没有就空着）。

    **口径与实况分开写** —— 「选了启用」和「实际跑了」是两件事，
    合并成一栏就看不出「选了却没跑」的节点。
    """
    data = view.get("testNodes") or {}
    rows = data.get("rows") or []
    if not rows:
        return ""
    tones = {"executed": "green", "partial": "amber",
             "not_run": "red", "skipped": "gray"}
    # **小节标题已经是「Test 节点执行情况」** —— 面板里不再重复一遍标题，
    # 只留一行合计（读者扫一眼就知道有几个跑了、几个跳了）。
    parts = ['<article class="panel">']
    parts.append('<p class="verification-total">%s</p>'
                 % _escape(data.get("summary") or ""))
    parts.append('<div class="table-scroll"><table class="test-node-table">')
    parts.append("<thead><tr><th>节点</th><th>本轮口径</th>"
                 "<th>实际执行</th><th>结论与说明</th></tr></thead><tbody>")
    for row in rows:
        execution = row.get("execution") or {}
        state = execution.get("state") or ""
        tone = tones.get(state, "gray")
        decision = row.get("decision") or ""
        if decision == u"跳过":
            decision_cell = '<span class="tag gray">跳过</span>'
        else:
            decision_cell = '<span class="tag blue">启用</span>'
            decision_cell += '<div class="cell-sub">%s</div>' % _escape(
                row.get("policy") or "")
        # **说明列放三样东西**（按优先级）：节点交上来的结论 → 跳过原因 →
        # 缺哪些产物。**跳过原因不进窄列** —— 挤在一列里会断成竖条，读不了。
        detail = execution.get("headline") or ""
        if not detail and decision == u"跳过":
            detail = row.get("skipReason") or ""
        if not detail and execution.get("missingEvidence"):
            detail = u"缺产物：%s" % u"、".join(execution.get("missingEvidence"))
        parts.append(
            '<tr class="test-node-row"><td>'
            '<span class="verify-name">%s%s</span></td>'
            "<td>%s</td><td>%s</td><td>%s</td></tr>"
            % (_icon("i-check"), _escape(row.get("label") or ""),
               decision_cell,
               _tag(tone, execution.get("label") or ""),
               _escape(detail) if detail else u"—"))
    parts.append("</tbody></table></div>")
    parts.append('<p class="coverage-note">「本轮口径」是这一轮打算做哪些节点；'
                 '「实际执行」按磁盘上真实留下的总结与产物判定 —— '
                 '选了启用但什么都没留下的节点，在这一列里会显示为未执行。</p>')
    parts.append("</article>")
    return "\n".join(parts)


def _rules_overview_panel(view):
    """6.1 云应用架构转型问题 —— 三个数字 + 覆盖口径。

    严重度分布不再画图：各档数量在 6.3 问题清单的筛选按钮上已有。
    """
    quality = view.get("quality") or {}
    issue_total = quality.get("issueTotal") or 0
    parts = [charts.stat_tiles([
        {"label": "规则条数", "value": quality.get("rulesTotal") or 0, "unit": "条"},
        {"label": "扫描文件数", "value": quality.get("scannedFiles") or 0, "unit": "个"},
        {"label": "命中问题数", "value": issue_total, "unit": "个",
         "tone": "red" if issue_total else "green"},
    ])]
    if not issue_total:
        parts.append('<p class="chart-note">本轮没有命中 —— '
                     '只说明当前规则范围内没有命中，不等于这一类没问题。</p>')
    parts.append('<p class="chart-note">规则只覆盖写法与结构 —— '
                 '业务逻辑、并发与大部分安全风险不在覆盖范围内'
                 '（见 <a class="md-link" href="#sec-7-6">7.6</a>）。</p>')
    return "\n".join(parts)


def _requirements_block(view):
    """2.1 验收标准清单 —— **机器判定与最终结论分列**。

    分列的理由：机器判定是脚本按测试产物算的，最终结论是模型 / 人工确认的。
    合成一列就会把机器判定读成人工确认。
    """
    section = view.get("requirements") or {}
    rows = section.get("rows") or []
    marks = {"pass": ("green", "✓ 已通过"), "fail": ("red", "✗ 未通过"),
             "pending": ("amber", STATUS_PENDING_LABEL)}
    machine_marks = {"通过": ("green", "通过"), "未通过": ("red", "未通过"),
                     "无证据": ("gray", "无证据")}
    parts = ['<div class="table-card">']
    parts.append('<div class="card-head"><h2 class="panel-title">%s验收标准清单</h2>'
                 '<span class="tag blue">%d 项</span>'
                 '<span class="card-sub">已验证 %d 项 · 未验证 %d 项</span></div>'
                 % (_icon("i-check"), len(rows),
                    _int(section.get("verified")), _int(section.get("unverified"))))
    parts.append('<div class="table-scroll"><table>')
    parts.append("<thead><tr><th>编号</th><th>验收标准</th><th>需求来源</th>"
                 "<th>机器判定</th><th>最终结论</th><th>结论出处</th>"
                 "<th>已验证</th><th>未验证</th><th>验证证据</th></tr></thead><tbody>")
    if not rows:
        parts.append('<tr><td colspan="9"><strong>未提供验收标准清单</strong>'
                     '<span class="cell-sub">feature 目录里没有 PRD.md，本次无法列出需求落实情况</span></td></tr>')
    for row in rows:
        tone, label = marks.get(row.get("mark") or "pending", marks["pending"])
        machine_tone, machine_label = machine_marks.get(
            row.get("machineVerdict") or "无证据", machine_marks["无证据"])
        evidence = row.get("evidence") or ""
        if evidence and evidence != "未提供":
            # **截图证据直接内嵌** —— 读者不用自己去翻文件。
            desc = '<div class="evidence">%s</div>' % _shot_html(evidence,
                                                               _feature_dir(view))
        else:
            desc = '<span class="cell-sub">未提供证据</span>'
        # **候选用例** —— 折叠展示，不把表格撑爆。
        candidates = row.get("candidates") or []
        if candidates:
            items = []
            for case in candidates:
                status = {"passed": "通过", "failed": "失败",
                          "skipped": "跳过"}.get(case.get("status") or "",
                                                case.get("status") or "")
                items.append("<li>%s · %s · %s</li>" % (
                    _escape(case.get("name") or ""), _escape(status),
                    _escape(case.get("source") or "")))
            desc += ('<details class="evidence-more"><summary>候选证据 %d 条</summary>'
                     '<ul>%s</ul></details>' % (len(candidates), "".join(items)))
        if row.get("downgradedReason"):
            desc += ('<div class="cell-sub">%s</div>'
                     % _escape(row.get("downgradedReason")))
        parts.append(
            '<tr class="acceptance-row"><td class="cell-id">%s</td>'
            '<td><strong>%s</strong></td><td>%s</td>'
            '<td>%s</td><td>%s</td><td>%s</td>'
            '<td class="number">%d</td><td class="number">%d</td><td>%s</td></tr>'
            % (_escape(row.get("id") or ""), _escape(row.get("text") or ""),
               _escape(row.get("source") or ""),
               _tag(machine_tone, machine_label), _tag(tone, label),
               _escape(row.get("verdictSource") or "未提供"),
               _int(row.get("done")), _int(row.get("total")) - _int(row.get("done")),
               desc))
    parts.append("</tbody></table></div>")
    parts.append(_pagination_footer(
        "acceptance", len(rows),
        ("共 <strong>%d</strong> 条 · 当前显示 <strong id=\"rangeStart\">1</strong>–"
         "<strong id=\"rangeEnd\">0</strong> 条<br><span>%s</span>")
        % (len(rows), _escape(section.get("footnote") or "")),
        [3, 10, 20], 3, "验收标准"))
    parts.append("</div>")
    parts.append('<p class="coverage-note">机器判定 = 插件按测试产物算出来的'
                 '（关联用例全过 / 有失败 / 没有用例关联）；最终结论 = 模型或人工确认的。'
                 '<strong>两者都不等于业务验收签字</strong>；%s = 尚未验证，报告不代判。</p>'
                 % STATUS_PENDING_LABEL)
    return "\n".join(parts)


def _changes_block(view, status=None):
    """5.1 / 5.2 / 5.4 变更对象清单 —— 按状态过滤。

    ``added`` / ``modified`` / ``removed``（删除与迁移）三张表。

    **每个筛选各自一套分页控件** —— 它们是独立的表，
    若共用同一套 id，页面上就会出现两组 ``id="changePrev"``，浏览器只认第一个。
    """
    section = view.get("changes") or {}
    all_rows = section.get("rows") or []
    rows = all_rows
    if status == "added":
        rows = [row for row in all_rows if row.get("status") == "added"]
    elif status == "modified":
        rows = [row for row in all_rows if row.get("status") == "modified"]
    elif status == "removed":
        rows = [row for row in all_rows
                if row.get("status") in ("deleted", "renamed")]
    # 分页 key 与行 class —— 三个口径互不相同，id 与选择器都不会撞。
    key = "change" if status is None else "change" + status[:1].upper() + status[1:]
    row_class = "change-row" if status is None else "change-row-%s" % status
    parts = []
    parts.append('<div class="chapter-stats"><span><strong>%d</strong>变更文件</span>'
                 '<span><strong>%d</strong>受影响入口</span></div>'
                 % (len(rows), len(section.get("entries") or [])))
    # **改动规模图** —— 文件数与行数单位不同，分两张图，不混在一根轴上；
    # 5.1 只画新增、5.2 只画修改，同一个数不在两节各画一遍。
    added_rows = [row for row in rows if row.get("status") == "added"]
    modified_rows = [row for row in rows if row.get("status") != "added"]
    added_lines = sum(int(row.get("added") or 0) for row in added_rows)
    deleted_lines = sum(int(row.get("deleted") or 0) for row in modified_rows)
    if status == "added":
        file_series = [{"label": "新增文件", "value": len(added_rows), "tone": "blue"}]
        line_series = [{"label": "新增行", "value": added_lines, "tone": "green"}]
    elif status == "modified":
        file_series = [{"label": "修改文件", "value": len(modified_rows), "tone": "amber"}]
        line_series = [{"label": "删除行", "value": deleted_lines, "tone": "red"}]
    else:
        file_series = [{"label": "新增文件", "value": len(added_rows), "tone": "blue"},
                       {"label": "修改文件", "value": len(modified_rows), "tone": "amber"}]
        line_series = [{"label": "新增行", "value": added_lines, "tone": "green"},
                       {"label": "删除行", "value": deleted_lines, "tone": "red"}]
    file_chart = charts.bar_chart(file_series, unit=" 个", label="改动文件数")
    line_chart = charts.bar_chart(line_series, unit=" 行", label="改动行数")
    if file_chart or line_chart:
        parts.append('<div class="chart-pair">%s%s</div>' % (file_chart, line_chart))
    if status is None:
        parts.append('<div class="change-groups">')
        for group in section.get("groups") or []:
            parts.append('<div class="change-group"><strong>%d</strong><span>%s</span></div>'
                         % (group.get("count") or 0, _escape(group.get("label") or "")))
        parts.append("</div>")

    parts.append('<div class="table-card"><div class="table-scroll"><table>')
    parts.append("<thead><tr><th>变更对象</th><th>类型</th><th>增 / 删</th>"
                 "<th>检视结果</th></tr></thead><tbody>")
    if not rows:
        parts.append('<tr><td colspan="4"><strong>没有变更文件</strong>'
                     '<span class="cell-sub">工作区没有未提交改动，或不是 git 仓库</span></td></tr>')
    for row in rows:
        row_status = {"added": "新增", "modified": "修改",
                      "deleted": "删除", "renamed": "迁移"}.get(
                          row.get("status"), "修改")
        tone = "blue" if row.get("status") == "added" else (
            "red" if row.get("status") == "deleted" else "gray")
        parts.append(
            '<tr class="%s"><td><span class="path">%s</span></td>'
            "<td>%s</td>"
            '<td class="number"><span class="add">+%d</span> / <span class="del">−%d</span></td>'
            "<td>%s</td></tr>"
            % (row_class, _escape(row.get("path") or ""), _tag(tone, row_status),
               row.get("added") or 0, row.get("deleted") or 0,
               _tag(row.get("tone") or "gray", row.get("result") or "")))
    parts.append("</tbody></table></div>")
    parts.append(_pagination_footer(
        key, len(rows),
        ("共 <strong>%d</strong> 条 · 当前显示 <strong id=\"%sRangeStart\">1</strong>–"
         "<strong id=\"%sRangeEnd\">0</strong> 条<br>"
         "<a class=\"text-link\" href=\"#ch-06\">查看问题清单%s</a>")
        % (len(rows), key, key, _icon("i-arrow")),
        [5, 10, 20], 5, "变更对象"))
    parts.append("</div>")
    return "\n".join(parts)


def _entry_block(view):
    """5.5 改动波及的入口 —— 直接入口与调用链上的间接入口。"""
    section = view.get("changes") or {}
    entries = section.get("entries") or []
    parts = ['<div class="table-card entry-card">']
    parts.append('<div class="card-head"><h2 class="panel-title">%s受影响入口</h2>'
                 '<span class="tag blue">%d 个</span>'
                 '<span class="card-sub">直接入口与反向调用链合并呈现</span></div>'
                 % (_icon("i-route"), len(entries)))
    parts.append('<div class="table-scroll"><table>')
    parts.append("<thead><tr><th>入口 / 方法</th><th>类型</th><th>调用链</th>"
                 "<th>关系</th></tr></thead><tbody>")
    if not entries:
        parts.append('<tr><td colspan="4"><strong>未识别到受影响入口</strong>'
                     '<span class="cell-sub">改动文件里没有注解式入口，调用链上也没有追到入口</span></td></tr>')
    for row in entries:
        parts.append(
            '<tr class="entry-row"><td><span class="path">%s</span></td>'
            '<td><span class="route-method">%s</span></td>'
            '<td><span class="chain">%s</span></td><td>%s</td></tr>'
            % (_escape(row.get("name") or ""), _escape(row.get("type") or ""),
               _escape(row.get("chain") or ""),
               _tag(row.get("tone") or "green", row.get("relation") or "")))
    parts.append("</tbody></table></div>")
    parts.append(_pagination_footer(
        "entry", len(entries),
        ("共 <strong>%d</strong> 条 · 当前显示 <strong id=\"entryRangeStart\">1</strong>–"
         "<strong id=\"entryRangeEnd\">0</strong> 条<br>"
         "<span>调用链按方法名匹配，最大追溯 3 层；反射、动态代理与跨仓库调用不在覆盖范围内。</span>")
        % len(entries),
        [2, 5, 10], 2, "受影响入口"))
    parts.append("</div>")
    return "\n".join(parts)


def _case_tone(status):
    """单条用例的状态 → 标签颜色。

    **精确匹配，不按子串判** ——「未通过」里也含「通过」，
    用 ``"通过" in status`` 会把失败的用例标成绿色。

    判定口径：

    - 明确写着「未通过」/「失败」/「不通过」→ 红；
    - 明确写着「通过」/「成功」→ 绿；
    - 「跳过」/「未执行」/「待」→ 灰；
    - **其余一律灰** —— 认不准就不给颜色，不猜。
    """
    text = to_text(status).strip()
    if not text:
        return "gray"
    if text in ("未通过", "失败", "不通过", "未通过（失败）"):
        return "red"
    if text in ("通过", "成功", "已通过"):
        return "green"
    if text in ("跳过", "已跳过", "未执行", "待确认", STATUS_PENDING):
        return "gray"
    # **含数字的状态**（「2 通过 / 1 失败」）—— 按数字判，不按子串。
    failed = re.search(r"(\d+)\s*失败", text)
    passed = re.search(r"(\d+)\s*通过", text)
    if failed and int(failed.group(1)) > 0:
        return "red"
    if passed and int(passed.group(1)) > 0:
        return "green"
    return "gray"


def _browser_case_block(view):
    """0.6 浏览器端到端用例清单 —— 一条用例一张卡：页面 / 截图 / 结论。

    **截图直接内联** —— 读者不用去翻目录找图，点了还能放大。

    **没有「遮挡」这一栏** —— 插件没有视觉能力，判不出图里有没有东西
    挡住主体，所以不摆一栏没依据的内容；
    「画面别被挡住」是**宿主 agent 截图时就该避开的**（提示词里写清楚了）。
    """
    data = view.get("browserCases") or {}
    cases = data.get("cases") or []
    if data.get("hidden"):
        return ('<div class="card-sub">本项目未做浏览器端到端测试 —— '
                '已在 hiddenEvidence 里整类声明为不适用。</div>')
    if not cases:
        return ('<div class="card-sub">本次没有浏览器端到端产物 —— '
                '没有 review/evidence/browser-test.json。没跑不是缺证据。</div>')

    parts = ['<div class="browser-cases">']
    if data.get("status"):
        parts.append('<p class="verification-total">总体结论：%s</p>'
                     % _escape(data.get("status") or ""))
    manual = data.get("manual") or []
    if manual:
        parts.append('<p class="card-sub">用户手动完成的步骤：%s</p>'
                     % _escape("、".join(manual)))
    for case in cases:
        status = case.get("status") or ""
        tone = _case_tone(status)
        parts.append('<div class="browser-case">')
        parts.append('<div class="browser-case-head">'
                     '<span class="browser-case-no">%d</span>'
                     '<span class="browser-case-name">%s</span>%s</div>'
                     % (_int(case.get("index")),
                        _escape(case.get("name") or ("用例 %d" % _int(case.get("index")))),
                        _tag(tone, status) if status else ""))
        parts.append('<div class="browser-case-meta">'
                     '<span class="cell-sub">要完成的页面</span>'
                     '<span class="cell-main">%s</span></div>'
                     % _escape(case.get("page") or "宿主未写明页面"))
        relative = case.get("relative") or ""
        if relative:
            try:
                from . import shots
                parts.append('<div class="browser-case-shot">%s</div>'
                             % shots.shot_html(relative, case.get("name") or "截图"))
            except Exception:
                parts.append('<div class="browser-case-shot"><span class="cell-sub">'
                             '截图无法内联</span></div>')
        else:
            parts.append('<div class="browser-case-shot"><span class="cell-sub">'
                         '未附截图</span></div>')
        parts.append("</div>")
    parts.append("</div>")
    return "".join(parts)


# **两组的口径** —— 写在表头下面。
#
# **功能性** = 对本次交付的**具体功能实现**做验证，证据来自代码也来自前端：
# 先需求（验收标准 / 业务场景 / 需求追溯），再代码（编译 / 单测 / 覆盖率），
# 最后前端（E2E / 浏览器端到端 / 真实环境联调）。
# **非功能性** = 对**代码本身**的判断：静态规则检出、独立代码评审、性能与压力测试。
#
# 这两句话是给读者看的口径声明 —— 分类有争议时，读者看的是它，不看代码。
GROUP_SCOPE = {
    # **页面正文是纯文本** —— 不写 Markdown 星号（会露出来）。
    "功能性验证": "口径：验证对象是本次交付的具体功能实现 —— 先需求、再代码、后前端，"
                  "证据既来自代码，也来自前端。",
    "非功能性验证": "口径：验证对象是代码本身 —— 这类检查给的是代码问题的判断，"
                    "不替代功能验收。",
}


def _verification_table(view):
    """0.4 验证覆盖一览 —— 功能性 / 非功能性各一张横表：通过打钩，已验证 / 未验证给数。

    每张表自带合计与分页；顶部一行给两张表加起来的总合计。
    每项的分母是真实条目数（见 ``overview._verification_table``）。
    """
    section = view.get("quality") or {}
    data = section.get("verification") or {}
    rows = data.get("rows") or []
    if not rows:
        return ""
    marks = {"pass": ("green", "✓ 已通过"), "fail": ("red", "✗ 未通过"),
             "partial": ("amber", "部分验证"), "none": ("gray", "未验证"),
             "na": ("gray", "不适用")}
    parts = ['<p class="verification-total">合计：已验证 %d 项 · 未验证 %d 项</p>'
             % (_int(data.get("done")), _int(data.get("pending")))]
    for group, key in (("功能性验证", "vfunc"), ("非功能性验证", "vnonfunc")):
        items = [item for item in rows if (item.get("group") or "") == group]
        if not items:
            continue
        done = sum(_int(item.get("done")) for item in items)
        pending = sum(_int(item.get("total")) - _int(item.get("done"))
                      for item in items)
        parts.append('<div class="table-card">')
        parts.append('<div class="card-head"><h2 class="panel-title">%s%s</h2>'
                     '<span class="tag blue">%d 项</span>'
                     '<span class="card-sub">已验证 %d 项 · 未验证 %d 项</span></div>'
                     % (_icon("i-test"), group, len(items), done, pending))
        scope = GROUP_SCOPE.get(group)
        if scope:
            parts.append('<p class="group-scope">%s</p>' % _escape(scope))
        parts.append('<div class="table-scroll"><table>')
        parts.append("<thead><tr><th>验证项</th><th>结果</th>"
                     "<th>已验证</th><th>未验证</th><th>状态说明</th></tr></thead><tbody>")
        for item in items:
            tone, label = marks.get(item.get("mark") or "none", marks["none"])
            na = item.get("mark") == "na"
            done_text = "—" if na else "%d" % _int(item.get("done"))
            pending_text = "—" if na else "%d" % (_int(item.get("total")) - _int(item.get("done")))
            desc = _tag(item.get("tone") or "gray", item.get("tag") or "")
            if item.get("text"):
                desc += '<span class="cell-sub">%s</span>' % _escape(item.get("text"))
            if item.get("evidence"):
                desc += '<div class="evidence">%s</div>' % _shot_html(
                    item.get("evidence"), _feature_dir(view))
            parts.append(
                '<tr class="verification-row %s-row"><td><span class="verify-name">%s%s</span></td>'
                "<td>%s</td>"
                '<td class="number">%s</td><td class="number">%s</td><td>%s</td></tr>'
                % (key, _icon(item.get("icon") or "i-check"),
                   _escape(item.get("name") or ""), _tag(tone, label),
                   done_text, pending_text, desc))
        parts.append("</tbody></table></div>")
        parts.append(_pagination_footer(
            key, len(items),
            ("共 <strong>%d</strong> 条 · 当前显示 <strong id=\"%sRangeStart\">1</strong>–"
             "<strong id=\"%sRangeEnd\">0</strong> 条") % (len(items), key, key),
            [5, 10, 20], 5, group))
        parts.append("</div>")
    parts.append('<p class="coverage-note">“未检出问题”仅表示当前规则范围内无命中，'
                 "不代表业务逻辑、并发与安全已得到完整验证。</p>")
    return "\n".join(parts)


def _dimension_explain(view):
    """四类检视问题的口径说明 —— 标题感叹号与表前导语共用这一段。"""
    dimensions = (view.get("quality") or {}).get("dimensions") or []
    return "四类检视问题口径：" + "；".join(
        "%s —— %s" % (row.get("name") or "", row.get("desc") or "")
        for row in dimensions)


def _dimension_block(view):
    """6.2 检视维度覆盖 —— 下钻到每条规则：验没验 / 几个问题 / 未验证原因，可按维度筛。"""
    section = view.get("quality") or {}
    rows = section.get("ruleRows") or []
    dimensions = section.get("dimensions") or []
    marks = {"pass": ("green", "✓ 已通过"), "fail": ("red", "✗ 未通过"),
             "none": ("gray", "未验证")}
    done = sum(_int(row.get("done")) for row in rows)
    pending = sum(_int(row.get("total")) - _int(row.get("done")) for row in rows)
    # **一行 = 一个检查项，不是一条规则** —— 一条规则包下可能有十几个检查项。
    # 把检查项数写成"条规则"会让人以为开了 53 条规则。
    rule_total = len(set(to_text(row.get("ruleId") or "") for row in rows))
    parts = ['<p class="coverage-note">%s</p>' % _escape(_dimension_explain(view))]
    parts.append('<div class="table-card">')
    parts.append('<div class="card-head"><h2 class="panel-title">%s检视维度覆盖</h2>'
                 '<span class="tag blue">%d 条规则 · %d 项检查</span>'
                 '<span class="card-sub">已验证 %d 项 · 未验证 %d 项</span></div>'
                 % (_icon("i-grid"), rule_total, len(rows), done, pending))
    counts = {}
    for row in rows:
        key = row.get("dimension") or ""
        counts[key] = counts.get(key, 0) + 1
    parts.append('<div class="issue-toolbar"><div class="filter-group" '
                 'id="dimensionFilter" aria-label="按规则维度筛选">')
    parts.append('<button class="filter-button active" data-filter="all">全部 %d 项</button>'
                 % len(rows))
    for dim in dimensions:
        parts.append('<button class="filter-button" data-filter="%s">%s %d 项</button>'
                     % (_escape(dim.get("id") or ""), _escape(dim.get("name") or ""),
                        counts.get(dim.get("id") or "", 0)))
    parts.append("</div></div>")
    parts.append('<div class="table-scroll"><table>')
    parts.append("<thead><tr><th>检查项</th><th>维度</th><th>结果</th><th>问题数</th>"
                 "<th>已验证</th><th>未验证原因</th></tr></thead><tbody>")
    if not rows:
        parts.append('<tr><td colspan="6"><strong>未提供规则执行记录</strong>'
                     '<span class="cell-sub">本轮没有可列出的检视规则</span></td></tr>')
    for row in rows:
        tone, label = marks.get(row.get("mark") or "none", marks["none"])
        desc = ('<span class="cell-sub">%s</span>' % _escape(row.get("desc"))
                if row.get("desc") else "")
        reason = (_escape(row.get("reason")) if row.get("reason")
                  else '<span class="cell-sub">—</span>')
        parts.append(
            '<tr class="dimension-row" data-dimension="%s">'
            '<td><strong>%s</strong><span class="cell-sub">%s · %s</span>%s</td>'
            '<td>%s</td><td>%s</td><td class="number">%d</td>'
            '<td class="number">%d</td><td>%s</td></tr>'
            % (_escape(row.get("dimension") or ""), _escape(row.get("name") or ""),
               _escape(row.get("ruleName") or ""), _escape(row.get("id") or ""), desc,
               _tag("red" if row.get("blocking") else "gray",
                    row.get("dimensionLabel") or ""),
               _tag(tone, label), _int(row.get("issues")),
               _int(row.get("done")), reason))
    parts.append("</tbody></table></div>")
    parts.append(_pagination_footer(
        "dimension", len(rows),
        ("共 <strong id=\"dimensionTotalCount\">%d</strong> 项检查 · 当前显示 "
         "<strong id=\"dimensionRangeStart\">1</strong>–"
         "<strong id=\"dimensionRangeEnd\">0</strong> 项<br>"
         "<span>筛选只缩小显示范围；打印与导出仍含全部检查项。</span>")
        % len(rows),
        [5, 10, 20], 10, "检视检查项"))
    parts.append("</div>")
    parts.append('<p class="coverage-note">未验证 = 该规则本轮未真正扫到代码，原因见「未验证原因」列；'
                 '✓ 已通过只说明当前规则范围内无命中，不代表没问题。</p>')
    return "\n".join(parts)


def _issue_block(view):
    """6.3 问题清单 —— 可按严重程度筛选、可搜索。"""
    section = view.get("quality") or {}
    issues = section.get("issues") or []
    counts = section.get("issueCounts") or {}
    parts = ['<div class="panel issues-panel">']
    parts.append('<div class="issue-toolbar" id="issueFilter">')
    parts.append('<div class="filter-group" aria-label="按严重程度筛选">')
    total = len(issues)
    parts.append('<button class="filter-button active" data-filter="all">全部 %d</button>' % total)
    for key, label in (("critical", "严重"), ("high", "高"), ("medium", "中"), ("low", "低")):
        count = counts.get(key) or 0
        parts.append('<button class="filter-button" data-filter="%s">%s %d</button>'
                     % (key, label, count))
    parts.append("</div>")
    parts.append('<label class="search">%s<input id="issueSearch" type="search" '
                 'placeholder="搜索问题、文件或规则" aria-label="搜索问题"></label>'
                 % _icon("i-search"))
    parts.append("</div>")

    parts.append('<div id="issueList">')
    if not issues:
        parts.append('<div class="empty-state visible" style="display:block">'
                     "本次未检出问题。静态规则覆盖不到业务逻辑、并发与安全。</div>")
    for issue in issues:
        parts.append(
            '<details class="finding" id="issue-%d" data-severity="%s" data-dimension="%s">'
            '<summary><span class="finding-tags">%s<span class="dim-tag">%s</span></span>'
            '<span class="finding-title"><strong>%s</strong><span class="path">%s</span></span>'
            "%s</summary>"
            '<div class="finding-detail"><div><h4>问题说明</h4><p>%s</p></div>'
            "<div><h4>建议动作</h4><p>%s</p></div></div></details>"
            % (issue.get("index") or 0, _escape(issue.get("severity") or "info"),
               _escape(issue.get("dimension") or ""),
               _tag(issue.get("severityTone") or "gray", issue.get("severityLabel") or ""),
               _escape(issue.get("dimension") or ""),
               _escape(issue.get("title") or ""),
               _escape("%s · %s" % (issue.get("location") or "", issue.get("rule") or "")
                       ).strip(" ·"),
               _icon("i-chevron").replace('class="icon"', 'class="icon chevron"'),
               _escape(issue.get("detail") or "（无）"),
               _escape(issue.get("suggestion") or "按规则建议修正后复跑检视")))
    parts.append("</div>")
    parts.append('<div class="empty-state" id="emptyState">没有符合当前筛选条件的问题</div>')
    parts.append(_pagination_footer(
        "issue", total,
        ("<span id=\"visibleCount\">匹配 %d / %d 条问题</span> · 当前显示 "
         "<strong id=\"issueRangeStart\">1</strong>–<strong id=\"issueRangeEnd\">0</strong> 条"
         "<br><span>%s</span>")
        % (total, total, _escape(section.get("scopeNote") or "")),
        [2, 5, 10], 2, "问题清单"))
    parts.append("</div>")
    return "\n".join(parts)


def _number(value):
    try:
        return round(float(value or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _duration_text(seconds):
    try:
        value = float(seconds or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value >= 3600:
        return "%d 小时 %02d 分" % (int(value // 3600), int((value % 3600) // 60))
    if value >= 60:
        return "%d 分 %02d 秒" % (int(value // 60), int(value % 60))
    return ("%.1f 秒" % value) if value < 10 else ("%d 秒" % int(value))


def _runtime_status(status):
    tone = {"ok": "green", "passed": "green", "running": "blue",
            "failed": "red", "timeout": "red", "error": "red",
            "stopped": "gray", "skipped": "amber"}.get(status or "", "gray")
    labels = {"ok": "成功", "passed": "通过", "running": "运行中",
              "failed": "失败", "timeout": "超时", "error": "出错",
              "stopped": "已停止", "skipped": "跳过"}
    return _tag(tone, labels.get(status or "", status or "未知"))


def _file_actions(file_info):
    if not file_info or not file_info.get("exists") or not file_info.get("url"):
        return ""
    url = _escape(file_info.get("url") or "")
    name = _escape((file_info.get("path") or "evidence").replace("\\", "/").split("/")[-1])
    return ('<div class="evidence-actions">'
            '<a class="button" href="%s" target="_blank" rel="noopener">打开</a>'
            '<a class="button" href="%s" download="%s">下载</a></div>'
            % (url, url, name))


def _test_cases_panel(view):
    groups = (view.get("runtime") or {}).get("testCases") or []
    if not groups:
        return ""
    parts = ['<div class="insight-panel" id="testCasePanel">',
             '<div class="insight-head"><h4>单测 / E2E 失败与跳过明细</h4>',
             '<div class="filter-group" id="caseFilter" aria-label="用例状态筛选">',
             '<button class="filter-button active" data-case-filter="problems">只看失败与跳过</button>',
             '<button class="filter-button" data-case-filter="all">全部用例</button>',
             '</div></div><div class="insight-body"><div class="case-list">']
    for group in groups:
        parts.append('<details class="check-card" open><summary><strong>%s</strong>'
                     '<span class="check-meta">%d 通过 · %d 失败 · %d 跳过</span></summary>'
                     '<div class="case-list" style="margin-top:10px">'
                     % (_escape(group.get("label") or ""), _int(group.get("passed")),
                        _int(group.get("failed")), _int(group.get("skipped"))))
        for case in group.get("cases") or []:
            status = case.get("status") or "skipped"
            duration = case.get("durationSeconds")
            duration_text = (" · %.2f s" % _number(duration)) if duration not in (None, "") else ""
            parts.append('<details class="case-row" data-case-status="%s"%s>'
                         '<summary>%s<span class="case-main"><strong>%s</strong>'
                         '<span class="case-sub">%s%s</span></span>'
                         '<span class="check-meta">%s</span></summary>'
                         '<div class="case-detail">'
                         % (_escape(status), ' hidden' if status == "passed" else "",
                            _runtime_status(status), _escape(case.get("name") or ""),
                            _escape(case.get("classname") or ""), _escape(duration_text),
                            _escape(case.get("source") or "")))
            if case.get("message"):
                parts.append('<p class="card-sub">%s</p>' % _escape(case.get("message")))
            if case.get("detail"):
                parts.append('<pre>%s</pre>' % _escape(case.get("detail")))
            if not case.get("message") and not case.get("detail"):
                parts.append('<p class="card-sub">产物没有提供更详细的原因。</p>')
            parts.append('</div></details>')
        parts.append('</div></details>')
    parts.append('</div><div class="empty-state" id="caseEmpty">当前筛选下没有用例</div></div></div>')
    return "".join(parts)


def _timeline_panel(view):
    """测试耗时与命令日志 —— 按阶段汇总 + 每条命令可展开看日志。

    **分页 + 筛选项** —— 命令条数跟构建规模走，动辄上百条：
    按「成功 / 失败与异常 / 运行中 / 跳过」筛，按阶段筛，翻页在筛完的结果里走。
    """
    data = (view.get("runtime") or {}).get("timeline") or {}
    entries = data.get("entries") or []
    if not entries:
        return ""
    phases = data.get("phases") or []
    phase_options = ['<option value="all">全部阶段</option>']
    for phase in phases:
        name = phase.get("phase") or ""
        if not name:
            continue
        phase_options.append('<option value="%s">%s</option>'
                              % (_escape(name), _escape(name)))
    parts = ['<div class="insight-panel" id="timelinePanel">',
             '<div class="insight-head"><h4>测试耗时与命令日志</h4>',
             '<div class="filter-group" id="logFilter" aria-label="命令状态筛选">',
             '<button class="filter-button active" data-log-filter="all">全部 %d</button>'
             % len(entries),
             '<button class="filter-button" data-log-filter="ok">成功</button>',
             '<button class="filter-button" data-log-filter="problem">失败与异常</button>',
             '<button class="filter-button" data-log-filter="running">运行中</button>',
             '<button class="filter-button" data-log-filter="skipped">跳过</button>',
             '</div>',
             '<label class="page-size">阶段<select id="logPhaseFilter" '
             'aria-label="按阶段筛选命令日志">']
    parts.append("".join(phase_options) + '</select></label></div>')
    parts.append('<div class="insight-body"><div class="insight-stats">')
    parts.append('<div class="insight-stat"><strong>%s</strong><span>累计耗时</span></div>'
                 '<div class="insight-stat"><strong>%d</strong><span>记录步骤</span></div>'
                 '<div class="insight-stat"><strong>%d</strong><span>仍在运行</span></div>'
                 '</div><div class="phase-list">'
                 % (_escape(_duration_text(data.get("totalSeconds"))),
                    len(entries), _int(data.get("running"))))
    for phase in phases:
        parts.append('<div class="phase-row"><span>%s</span>'
                     '<span class="bar-track"><span class="bar-fill" style="width:%s%%"></span></span>'
                     '<span>%s · %d 步</span></div>'
                     % (_escape(phase.get("phase") or "other"),
                        _escape("%.1f" % _number(phase.get("percent"))),
                        _escape(_duration_text(phase.get("durationSeconds"))),
                        _int(phase.get("count"))))
    parts.append('</div><div class="log-list" style="margin-top:14px">')
    for item in entries:
        log = item.get("log") or {}
        parts.append('<details class="log-item" data-log-phase="%s" data-log-status="%s">'
                     '<summary>%s'
                     '<span class="log-main"><strong>%s</strong>'
                     '<span class="log-sub">%s · %s · %s</span></span>'
                     '<span class="check-meta">%s</span></summary>'
                     '<div class="log-detail">'
                     % (_escape(item.get("phase") or ""),
                        _escape(item.get("status") or ""),
                        _runtime_status(item.get("status")), _escape(item.get("step") or ""),
                        _escape(item.get("phase") or ""),
                        _escape(item.get("startedAt") or ""),
                        _escape(item.get("detail") or ""),
                        _escape(_duration_text(item.get("durationSeconds")))))
        if item.get("detail"):
            parts.append('<p class="card-sub">%s</p>' % _escape(item.get("detail")))
        if log.get("exists"):
            parts.append(_file_actions(log))
        if log.get("preview"):
            parts.append('<pre>%s</pre>' % _escape(log.get("preview")))
        parts.append('</div></details>')
    parts.append('</div><div class="empty-state" id="logEmpty">当前筛选下没有命令记录</div>')
    parts.append(_pagination_footer(
        "log", len(entries),
        ("共 <strong id=\"logTotal\">%d</strong> 条 · 当前显示 "
         "<strong id=\"logRangeStart\">1</strong>–<strong id=\"logRangeEnd\">0</strong> 条")
        % len(entries),
        [10, 20, 50], 10, "命令日志"))
    parts.append('</div></div>')
    return "".join(parts)


def _readiness_panel(view):
    data = (view.get("runtime") or {}).get("checks") or {}
    checks = data.get("checks") or []
    services = data.get("services") or []
    resources = data.get("resources") or []
    if not any(item.get("available") for item in checks) and not services and not resources:
        return ""
    parts = ['<div class="insight-panel" id="readinessPanel">',
             '<div class="insight-head"><h4>测试前置与证据自检</h4>'
             '<span class="card-sub">只展示已落盘的检查结果，不把“没检查”当通过</span></div>',
             '<div class="insight-body"><div class="check-list">']
    for check in checks:
        problems = check.get("problems") or []
        errors = len([item for item in problems if item.get("level") == "error"])
        warns = len([item for item in problems if item.get("level") != "error"])
        parts.append('<details class="check-card"%s><summary><strong>%s</strong>'
                     '<span class="check-meta">%s</span></summary>'
                     % (" open" if errors else "", _escape(check.get("label") or ""),
                        _escape(check.get("checkedAt") or "未生成")))
        if not check.get("available"):
            parts.append('<p class="card-sub">尚未生成这份检查结果。</p>')
        elif not problems and not check.get("notes"):
            parts.append('<p class="card-sub">结果中未记录要改或提醒项。</p>')
        for item in problems:
            parts.append('<div class="problem %s"><strong>%s</strong> %s</div>'
                         % (_escape(item.get("level") or "warn"),
                            _escape(item.get("area") or "检查"),
                            _escape(item.get("message") or "")))
        for item in check.get("notes") or []:
            parts.append('<div class="problem note">%s</div>'
                         % _escape(item.get("message") or ""))
        parts.append('<p class="card-sub">%d 处要改 · %d 处提醒 · 证据：%s</p>'
                     % (errors, warns, _escape(check.get("path") or "")))
        parts.append('</details>')
    parts.append('</div>')
    if resources:
        parts.append('<h5 style="margin:16px 0 8px">环境资源就绪情况</h5>'
                     '<div class="table-scroll"><table><thead><tr><th>资源</th><th>类型</th>'
                     '<th>状态</th><th>探测方式</th><th>明细</th></tr></thead><tbody>')
        for item in resources:
            parts.append('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
                         % (_escape(item.get("name") or ""), _escape(item.get("type") or ""),
                            _tag("green" if item.get("ready") else "red",
                                 "已就绪" if item.get("ready") else "未就绪"),
                            _escape(item.get("method") or ""), _escape(item.get("detail") or "")))
        parts.append('</tbody></table></div>')
    if services:
        parts.append('<h5 style="margin:16px 0 8px">测试服务托管记录</h5>'
                     '<div class="table-scroll"><table><thead><tr><th>服务</th><th>状态</th>'
                     '<th>就绪</th><th>PID</th><th>启动时间</th><th>停止原因 / 错误</th>'
                     '<th>日志</th></tr></thead><tbody>')
        for item in services:
            reason = item.get("stopReason") or item.get("error") or "—"
            parts.append('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>'
                         '<td>%s</td><td>%s</td></tr>'
                         % (_escape(item.get("name") or ""), _runtime_status(item.get("status")),
                            _tag("green" if item.get("ready") else "gray",
                                 "是" if item.get("ready") else "否"),
                            _escape(item.get("pid")), _escape(item.get("startedAt") or ""),
                            _escape(reason), _file_actions(item.get("log"))))
        parts.append('</tbody></table></div>')
    parts.append('</div></div>')
    return "".join(parts)


def _ab_panel(view):
    data = (view.get("runtime") or {}).get("ab") or {}
    rows = data.get("rows") or []
    if not rows:
        return ""
    parts = ['<div class="insight-panel" id="abComparePanel">',
             '<div class="insight-head"><h4>版本回归测试交互式下钻</h4>'
             '<div class="filter-group" id="abFilter" aria-label="版本回归测试筛选">',
             '<button class="filter-button active" data-ab-filter="all">全部 %d</button>'
             '<button class="filter-button" data-ab-filter="diff">有差异</button>'
             '<button class="filter-button" data-ab-filter="slower">耗时回退</button>'
             '<button class="filter-button" data-ab-filter="error">请求出错</button>'
             '</div></div><div class="insight-body"><div class="ab-list">'
             % len(rows)]
    for index, item in enumerate(rows, 1):
        diff = not item.get("bodyEqual") or item.get("oldStatus") != item.get("newStatus")
        error = bool(item.get("oldError") or item.get("newError"))
        flags = "diff" if diff else ""
        if item.get("slower"):
            flags = (flags + " slower").strip()
        if error:
            flags = (flags + " error").strip()
        endpoint = "%s %s" % (item.get("method") or "", item.get("path") or "")
        parts.append('<details class="ab-row" data-ab-flags="%s">'
                     '<summary><span class="browser-case-no">%d</span>'
                     '<span class="ab-main"><strong>%s</strong>'
                     '<span class="ab-sub">%s → %s · %s → %s ms · Δ%s%%</span></span>'
                     '%s%s</summary><div class="ab-detail">'
                     % (_escape(flags), index, _escape(item.get("name") or endpoint.strip()),
                        _escape(item.get("oldStatus") or 0), _escape(item.get("newStatus") or 0),
                        _escape(item.get("oldMedianMs")), _escape(item.get("newMedianMs")),
                        _escape("%+.1f" % _number(item.get("deltaPct"))),
                        _tag("red" if diff else "green", "响应不同" if diff else "响应一致"),
                        _tag("amber" if item.get("slower") else "gray",
                             "耗时回退" if item.get("slower") else "耗时正常")))
        if item.get("diffFields"):
            parts.append('<p class="card-sub">差异字段：%s%s</p>'
                         % (_escape("、".join(item.get("diffFields") or [])),
                            (" 等 %d 处" % _int(item.get("diffTotal")))
                            if _int(item.get("diffTotal")) > len(item.get("diffFields") or []) else ""))
        for field in item.get("diffs") or []:
            parts.append('<div class="diff-cell"><span>%s</span><div class="diff-grid">'
                         '<div class="diff-cell"><span>旧值</span><pre>%s</pre></div>'
                         '<div class="diff-cell"><span>新值</span><pre>%s</pre></div></div></div>'
                         % (_escape(field.get("path") or "(响应体)"),
                            _escape(field.get("old")), _escape(field.get("new"))))
        if item.get("oldError") or item.get("newError"):
            parts.append('<div class="problem error">旧：%s<br>新：%s</div>'
                         % (_escape(item.get("oldError") or "无"),
                            _escape(item.get("newError") or "无")))
        parts.append('<h5 style="margin:14px 0 6px">每次请求耗时</h5>')
        for label, values, bars, css in (("旧", item.get("oldMs") or [], item.get("oldBars") or [], ""),
                                         ("新", item.get("newMs") or [], item.get("newBars") or [], " new")):
            parts.append('<div class="latency-row"><span>%s</span><span class="latency-bars">'
                         % _escape(label))
            for value, width in zip(values, bars):
                parts.append('<span class="latency-bar%s" style="width:%s%%" title="%s ms"></span>'
                             % (css, _escape(width), _escape(value)))
            parts.append('</span><span>%s ms</span></div>'
                         % _escape(" / ".join(str(value) for value in values) or "无"))
        parts.append('</div></details>')
    parts.append('</div><div class="empty-state" id="abEmpty">当前筛选下没有版本回归测试接口</div></div></div>')
    return "".join(parts)


def _evidence_index_block(view):
    """11.3 证据索引 —— 产物 → 作用 → 有没有。

    **分页 + 筛选项** —— 证据文件动辄几十条，一屏铺开没法看：
    按「已生成 / 未生成」筛，再按关键词搜，翻页在筛完的结果里走。
    """
    rows = (view.get("evidenceIndex") or {}).get("rows") or []
    present = len([row for row in rows
                   if (row.get("file") or {}).get("exists")
                   or row.get("state") == "存在"])
    parts = ['<div class="insight-panel" id="evidenceCenter">',
             '<div class="insight-head"><h4>证据中心</h4>'
             '<div class="filter-group" id="evidenceFilter" aria-label="证据状态筛选">',
             '<button class="filter-button active" data-evidence-filter="all">全部 %d</button>'
             % len(rows),
             '<button class="filter-button" data-evidence-filter="present">已生成 %d</button>'
             % present,
             '<button class="filter-button" data-evidence-filter="missing">未生成 %d</button>'
             % (len(rows) - present),
             '</div>',
             '<label class="search">%s<input id="evidenceSearch" type="search" '
             'placeholder="搜索证据文件" aria-label="搜索证据文件"></label></div>'
             '<div class="insight-body"><div class="evidence-list">'
             % _icon("i-search")]
    for row in rows:
        info = row.get("file") or {}
        exists = info.get("exists") or row.get("state") == "存在"
        path = row.get("path") or ""
        parts.append('<details class="evidence-row" data-evidence-text="%s" '
                     'data-evidence-state="%s">'
                     '<summary>%s<span class="evidence-main"><strong>%s</strong>'
                     '<span class="evidence-sub">%s · %s · %s</span></span>%s</summary>'
                     '<div class="evidence-detail">'
                     % (_escape((path + " " + (row.get("description") or "")).lower()),
                        "present" if exists else "missing",
                        _tag("green" if exists else "gray", row.get("state") or ("存在" if exists else "缺失")),
                        _escape(path), _escape(row.get("description") or ""),
                        _escape(info.get("sizeText") or "—"),
                        _escape(info.get("modifiedAt") or "—"),
                        _file_actions(info)))
        if info.get("kind") == "image" and info.get("url"):
            parts.append('<a class="shot" href="%s"><img class="evidence-thumb" src="%s" alt="%s"></a>'
                         % (_escape(info.get("url")), _escape(info.get("url")), _escape(path)))
        if info.get("preview"):
            parts.append('<details class="evidence-preview"><summary>预览（已脱敏）</summary>'
                         '<pre>%s</pre></details>' % _escape(info.get("preview")))
        elif exists and info.get("kind") == "text" and info.get("size", 0) > 256 * 1024:
            parts.append('<p class="card-sub">文件超过 256 KB，页面不内嵌预览，请打开原文件。</p>')
        elif not exists:
            parts.append('<p class="card-sub">这份产物尚未生成。</p>')
        parts.append('</div></details>')
    parts.append('</div><div class="empty-state" id="evidenceEmpty">没有匹配的证据文件</div>')
    parts.append(_pagination_footer(
        "evidence", len(rows),
        ("共 <strong id=\"evidenceTotal\">%d</strong> 条 · 当前显示 "
         "<strong id=\"evidenceRangeStart\">1</strong>–<strong id=\"evidenceRangeEnd\">0</strong> 条")
        % len(rows),
        [10, 20, 50], 10, "证据中心"))
    parts.append('</div></div>')
    return "".join(parts)


def _footer(view):
    return ('<footer class="report-footer"><p>AI 编码交付总览 · 报告仅汇总需求、代码差异与已有证据，'
            "不代表人工批准合入。<br>机器可读数据：AI_DELIVERY_REPORT.json · "
            "原始检视：review/review.json</p>"
            '<a class="back-top" href="#part-00">回到顶部%s</a></footer>' % _icon("i-up"))


# ── 脚本（分页 / 筛选 / 侧栏 / 打印） ─────────────────────────────────────

_JS = r"""
(function () {
  var body = document.body;
  var menuButton = document.getElementById('menuButton');
  var backdrop = document.getElementById('backdrop');
  function closeMenu() { body.classList.remove('sidebar-open'); }
  if (menuButton) menuButton.addEventListener('click', function () { body.classList.toggle('sidebar-open'); });
  if (backdrop) backdrop.addEventListener('click', closeMenu);
  Array.prototype.forEach.call(document.querySelectorAll('.side-nav a'), function (link) {
    link.addEventListener('click', closeMenu);
  });

  /* ---------- 侧栏树：篇（父目录）收起 / 展开 ---------- */
  function setPartOpen(item, open) {
    if (!item) return;
    item.setAttribute('data-open', open ? 'true' : 'false');
    var button = item.querySelector('.side-part-btn');
    if (button) { button.setAttribute('aria-expanded', open ? 'true' : 'false'); }
  }
  Array.prototype.slice.call(document.querySelectorAll('.side-part')).forEach(function (item) {
    var button = item.querySelector('.side-part-btn');
    if (!button) return;
    button.addEventListener('click', function () {
      setPartOpen(item, item.getAttribute('data-open') !== 'true');
    });
  });

  var printButton = document.getElementById('printButton');
  if (printButton) printButton.addEventListener('click', function () { window.print(); });

  var expandButton = document.getElementById('expandButton');
  if (expandButton) {
    expandButton.addEventListener('click', function () {
      var details = Array.prototype.slice.call(document.querySelectorAll(
        '.finding, .case-row, .ab-row, .log-item, .evidence-row'));
      var shouldOpen = details.some(function (item) { return !item.open; });
      details.forEach(function (item) { item.open = shouldOpen; });
      var label = expandButton.querySelector('span');
      if (label) label.textContent = shouldOpen ? '收起明细' : '展开明细';
    });
  }

  var downloadButton = document.getElementById('downloadButton');
  if (downloadButton) {
    downloadButton.addEventListener('click', function () {
      var text = window.__REPORT_FULL_MARKDOWN__ || '';
      var blob = new Blob([text], { type: 'text/markdown;charset=utf-8' });
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url;
      a.download = (window.__REPORT_FEATURE_ID__ || 'feature') + '-交付总览.md';
      document.body.appendChild(a);
      a.click();
      setTimeout(function () { document.body.removeChild(a); URL.revokeObjectURL(url); }, 0);
    });
  }

  /* ---------- 分页 ---------- */
  function initPagination(options) {
    var rows = Array.prototype.slice.call(document.querySelectorAll(options.rows));
    var pageSize = document.getElementById(options.pageSize);
    var previous = document.getElementById(options.previous);
    var next = document.getElementById(options.next);
    var rangeStart = document.getElementById(options.rangeStart);
    var rangeEnd = document.getElementById(options.rangeEnd);
    var indicator = document.getElementById(options.indicator);
    var totalEl = options.total ? document.getElementById(options.total) : null;
    var page = 1;
    /* 这张表在页面上不存在（没有该筛选的表）—— 直接跳过，别让 null 报错 */
    if (!pageSize || !previous || !next) { return null; }
    function render() {
      /* 筛选先缩小集合，分页在缩小后的集合里翻页 */
      var visible = options.match ? rows.filter(options.match) : rows;
      var size = Number(pageSize.value);
      var pageCount = Math.max(1, Math.ceil(visible.length / size));
      page = Math.min(page, pageCount);
      var start = (page - 1) * size;
      var end = Math.min(start + size, visible.length);
      rows.forEach(function (row) { row.hidden = true; });
      visible.slice(start, end).forEach(function (row) { row.hidden = false; });
      /* 一行都没有时不要显示 "1–0" —— 显示 "0" */
      if (rangeStart) { rangeStart.textContent = visible.length ? start + 1 : 0; }
      if (rangeEnd) { rangeEnd.textContent = end; }
      if (totalEl) { totalEl.textContent = visible.length; }
      if (indicator) { indicator.textContent = page + ' / ' + pageCount + ' 页'; }
      previous.disabled = page === 1;
      next.disabled = page === pageCount;
    }
    if (!rows.length) {
      /* 一行都没有：区间显示 0，别留个 "1–0" 的怪数字 */
      if (rangeStart) { rangeStart.textContent = 0; }
      if (rangeEnd) { rangeEnd.textContent = 0; }
      if (totalEl) { totalEl.textContent = 0; }
      previous.disabled = true;
      next.disabled = true;
      return { reset: render };
    }
    pageSize.addEventListener('change', function () { page = 1; render(); });
    previous.addEventListener('click', function () { if (page > 1) { page--; render(); } });
    next.addEventListener('click', function () {
      var visible = options.match ? rows.filter(options.match) : rows;
      var pageCount = Math.ceil(visible.length / Number(pageSize.value));
      if (page < pageCount) { page++; render(); }
    });
    render();
    return { reset: function () { page = 1; render(); } };
  }

  initPagination({ rows: '.acceptance-row', pageSize: 'acceptancePageSize', previous: 'acceptancePrev', next: 'acceptanceNext', rangeStart: 'rangeStart', rangeEnd: 'rangeEnd', indicator: 'acceptanceIndicator' });
  initPagination({ rows: '.change-row', pageSize: 'changePageSize', previous: 'changePrev', next: 'changeNext', rangeStart: 'changeRangeStart', rangeEnd: 'changeRangeEnd', indicator: 'changeIndicator' });
  /* 5.1 新增文件、5.2 修改文件 —— 两张表各自一套分页控件（id 不能重） */
  initPagination({ rows: '.change-row-added', pageSize: 'changeAddedPageSize', previous: 'changeAddedPrev', next: 'changeAddedNext', rangeStart: 'changeAddedRangeStart', rangeEnd: 'changeAddedRangeEnd', indicator: 'changeAddedIndicator' });
  initPagination({ rows: '.change-row-modified', pageSize: 'changeModifiedPageSize', previous: 'changeModifiedPrev', next: 'changeModifiedNext', rangeStart: 'changeModifiedRangeStart', rangeEnd: 'changeModifiedRangeEnd', indicator: 'changeModifiedIndicator' });
  /* 5.4 删除与迁移的文件 —— 第三张表，控件 id 同样不能撞 */
  initPagination({ rows: '.change-row-removed', pageSize: 'changeRemovedPageSize', previous: 'changeRemovedPrev', next: 'changeRemovedNext', rangeStart: 'changeRemovedRangeStart', rangeEnd: 'changeRemovedRangeEnd', indicator: 'changeRemovedIndicator' });
  initPagination({ rows: '.entry-row', pageSize: 'entryPageSize', previous: 'entryPrev', next: 'entryNext', rangeStart: 'entryRangeStart', rangeEnd: 'entryRangeEnd', indicator: 'entryIndicator' });
  /* 0.3 阻断及风险关注问题：等级 + 出自章节组合筛，分页联动 */
  var attentionFilter = 'all';
  var attentionChapterFilter = 'all';
  var attentionRows = Array.prototype.slice.call(document.querySelectorAll('.attention-item'));
  var attentionEmpty = document.getElementById('attentionEmpty');
  var attentionChapterSelect = document.getElementById('attentionChapterFilter');
  function attentionMatch(row) {
    var groupMatch = attentionFilter === 'all' || row.getAttribute('data-group') === attentionFilter;
    var chapterMatch = attentionChapterFilter === 'all' || row.getAttribute('data-chapter') === attentionChapterFilter;
    return groupMatch && chapterMatch;
  }
  function updateAttentionEmpty() {
    if (attentionEmpty) {
      attentionEmpty.classList.toggle('visible', attentionRows.filter(attentionMatch).length === 0);
    }
  }
  var attentionPagination = initPagination({ rows: '.attention-item', pageSize: 'attentionPageSize', previous: 'attentionPrev', next: 'attentionNext', rangeStart: 'attentionRangeStart', rangeEnd: 'attentionRangeEnd', indicator: 'attentionIndicator', total: 'attentionTotal', match: attentionMatch });
  Array.prototype.forEach.call(document.querySelectorAll('#attentionFilter .filter-button'), function (button) {
    button.addEventListener('click', function () {
      attentionFilter = button.getAttribute('data-filter');
      Array.prototype.forEach.call(document.querySelectorAll('#attentionFilter .filter-button'), function (item) {
        item.classList.toggle('active', item === button);
      });
      if (attentionPagination) { attentionPagination.reset(); }
      updateAttentionEmpty();
    });
  });
  if (attentionChapterSelect) {
    attentionChapterSelect.addEventListener('change', function () {
      attentionChapterFilter = attentionChapterSelect.value;
      if (attentionPagination) { attentionPagination.reset(); }
      updateAttentionEmpty();
    });
  }
  /* 6.2 规则表：按维度筛 + 分页联动（筛完回到第 1 页） */
  var ruleFilter = 'all';
  var rulePagination = initPagination({ rows: '.dimension-row', pageSize: 'dimensionPageSize', previous: 'dimensionPrev', next: 'dimensionNext', rangeStart: 'dimensionRangeStart', rangeEnd: 'dimensionRangeEnd', indicator: 'dimensionIndicator', total: 'dimensionTotalCount', match: function (row) { return ruleFilter === 'all' || row.getAttribute('data-dimension') === ruleFilter; } });
  Array.prototype.forEach.call(document.querySelectorAll('#dimensionFilter .filter-button'), function (button) {
    button.addEventListener('click', function () {
      ruleFilter = button.getAttribute('data-filter');
      Array.prototype.forEach.call(document.querySelectorAll('#dimensionFilter .filter-button'), function (item) {
        item.classList.toggle('active', item === button);
      });
      if (rulePagination) { rulePagination.reset(); }
    });
  });
  initPagination({ rows: '.vfunc-row', pageSize: 'vfuncPageSize', previous: 'vfuncPrev', next: 'vfuncNext', rangeStart: 'vfuncRangeStart', rangeEnd: 'vfuncRangeEnd', indicator: 'vfuncIndicator' });
  initPagination({ rows: '.vnonfunc-row', pageSize: 'vnonfuncPageSize', previous: 'vnonfuncPrev', next: 'vnonfuncNext', rangeStart: 'vnonfuncRangeStart', rangeEnd: 'vnonfuncRangeEnd', indicator: 'vnonfuncIndicator' });

  /* ---------- 侧栏高亮 ---------- */
  /* **按滚动位置算当前章**，不用 IntersectionObserver ——
     跳到某一**小节**（0.4 / 2.1 / 0.3）时，章标题常常不在视野里，
     IO 不会触发，侧栏就停在上一章，看着像"没跳过去"。
     口径：当前章 = 最后一个「章头已经越过视口上方 140px」的章；滚到底 = 最后一章。 */
  var navLinks = Array.prototype.slice.call(document.querySelectorAll('.side-nav a'));
  var chapters = Array.prototype.slice.call(document.querySelectorAll('.chapter[id]'));
  var ACTIVE_OFFSET = 140;
  function syncActiveNav() {
    if (!chapters.length) return;
    var current = chapters[0];
    for (var i = 0; i < chapters.length; i++) {
      if (chapters[i].getBoundingClientRect().top - ACTIVE_OFFSET <= 0) { current = chapters[i]; }
    }
    /* 滚到底 —— 最后一章 */
    if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4) {
      current = chapters[chapters.length - 1];
    }
    var activeLink = null;
    navLinks.forEach(function (link) {
      var isActive = link.getAttribute('href') === '#' + current.id;
      link.classList.toggle('active', isActive);
      if (isActive) { activeLink = link; }
    });
    /* 当前章所在的篇是收起状态 —— 自动展开它，别让高亮条目藏在合起来的目录里 */
    if (activeLink && activeLink.closest) {
      var host = activeLink.closest('.side-part');
      if (host && host.getAttribute('data-open') !== 'true') { setPartOpen(host, true); }
    }
  }
  var navTicking = false;
  function onScroll() {
    if (navTicking) return;
    navTicking = true;
    window.requestAnimationFrame(function () { navTicking = false; syncActiveNav(); });
  }
  window.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onScroll);
  /* 锚点跳转（指标卡、正文里的链接）—— 跳完立刻把侧栏对到那一章 */
  window.addEventListener('hashchange', onScroll);
  syncActiveNav();

  /* ---------- 内容指纹刷新（http 打开时有效） ---------- */
  (function refresh() {
    var stateLabel = document.getElementById('reportState');
    var staleBanner = document.getElementById('reportStaleBanner');
    var reloadButton = document.getElementById('reloadReportButton');
    var currentFingerprint = window.__REPORT_FINGERPRINT__ || '';
    var currentRunId = window.__REPORT_RUN_ID__ || '';
    var generatedAt = window.__REPORT_GENERATED_AT__ || '';
    function label(text, tone) {
      if (!stateLabel) return;
      stateLabel.textContent = text;
      stateLabel.className = 'report-state' + (tone ? ' ' + tone : '');
    }
    function stale(latest) {
      if (staleBanner) {
        staleBanner.classList.add('visible');
        var text = staleBanner.querySelector('span');
        if (text) text.textContent = '报告输入内容已变化，正在自动刷新；若页面未更新，请手动刷新。';
      }
      label('内容已更新', 'stale');
      var marker = 'report=' + encodeURIComponent(latest || '');
      if (location.search.indexOf(marker) !== -1) return;
      try {
        if (sessionStorage.getItem('autobiz-report-refresh') === latest) return;
        sessionStorage.setItem('autobiz-report-refresh', latest);
      } catch (error) { /* 无存储权限时仍可跳转一次 */ }
      location.replace('review.html?' + marker);
    }
    function sourceStale() {
      if (staleBanner) {
        staleBanner.classList.add('visible');
        var text = staleBanner.querySelector('span');
        if (text) text.textContent = '输入证据已变化，等待报告重新生成；报告更新后会自动刷新。';
      }
      label('证据已变化', 'stale');
    }
    function checkSources(sources) {
      if (!sources || !sources.length) return Promise.resolve(false);
      return Promise.all(sources.slice(0, 40).map(function (source) {
        var sourceUrl = source.path.split('/').map(encodeURIComponent).join('/');
        return fetch(sourceUrl, { method: 'HEAD', cache: 'no-store' })
          .then(function (response) {
            if (!response.ok) return true;
            var length = response.headers.get('content-length');
            var modified = response.headers.get('last-modified');
            if (length !== null && Number(length) !== Number(source.size)) return true;
            if (modified) {
              var expectedMs = source.mtimeNs / 1000000;
              var actualMs = Date.parse(modified);
              if (isNaN(actualMs) || Math.abs(actualMs - expectedMs) > 1000) return true;
            }
            return false;
          }).catch(function () { return false; });
      })).then(function (results) {
        return results.some(function (changed) { return changed; });
      });
    }
    if (reloadButton) reloadButton.addEventListener('click', function () { location.reload(); });
    if (location.protocol === 'file:') {
      label('静态快照', '');
      if (stateLabel) stateLabel.title = '生成于 ' + (generatedAt || '未知时间') + '；file:// 下不自动读取磁盘变化';
      return;
    }
    if (!window.fetch) { label('自动刷新不可用', 'stale'); return; }
    label('检查更新', '');
    function fetchJson(path) {
      return fetch(path, { cache: 'no-store' }).then(function (response) {
        return response.ok ? response.json() : null;
      });
    }
    function check() {
      fetchJson('review/report-state.json').then(function (state) {
        if (state && state.fingerprint) {
          if (currentFingerprint && state.fingerprint !== currentFingerprint) {
            stale(state.fingerprint);
          } else {
            checkSources(state.sources).then(function (changed) {
              if (changed) {
                sourceStale();
              } else {
                label('已是最新', 'live');
                if (staleBanner) staleBanner.classList.remove('visible');
              }
            });
          }
          return;
        }
        return fetchJson('review/review.json').then(function (payload) {
          if (!payload) return;
          var review = payload.review || payload;
          if (currentRunId && review.runId && currentRunId !== review.runId) {
            stale(review.runId);
          } else {
            label('已连接', 'live');
          }
        });
      }).catch(function () { label('状态未知', ''); });
    }
    check();
    setInterval(check, 30000);
  })();

  /* ---------- 用例 / 版本回归测试 / 证据筛选 ---------- */
  var caseFilter = 'problems';
  var caseRows = Array.prototype.slice.call(document.querySelectorAll('.case-row'));
  var caseEmpty = document.getElementById('caseEmpty');
  function renderCases() {
    var visible = 0;
    caseRows.forEach(function (row) {
      row.hidden = caseFilter === 'problems' && row.getAttribute('data-case-status') === 'passed';
      if (!row.hidden) visible++;
    });
    if (caseEmpty) caseEmpty.classList.toggle('visible', visible === 0);
  }
  Array.prototype.forEach.call(document.querySelectorAll('#caseFilter .filter-button'), function (button) {
    button.addEventListener('click', function () {
      caseFilter = button.getAttribute('data-case-filter');
      Array.prototype.forEach.call(document.querySelectorAll('#caseFilter .filter-button'), function (item) {
        item.classList.toggle('active', item === button);
      });
      renderCases();
    });
  });
  renderCases();

  var abFilter = 'all';
  var abRows = Array.prototype.slice.call(document.querySelectorAll('.ab-row'));
  var abEmpty = document.getElementById('abEmpty');
  function renderAb() {
    var visible = 0;
    abRows.forEach(function (row) {
      var flags = row.getAttribute('data-ab-flags') || '';
      row.hidden = abFilter !== 'all' && flags.split(' ').indexOf(abFilter) === -1;
      if (!row.hidden) visible++;
    });
    if (abEmpty) abEmpty.classList.toggle('visible', visible === 0);
  }
  Array.prototype.forEach.call(document.querySelectorAll('#abFilter .filter-button'), function (button) {
    button.addEventListener('click', function () {
      abFilter = button.getAttribute('data-ab-filter');
      Array.prototype.forEach.call(document.querySelectorAll('#abFilter .filter-button'), function (item) {
        item.classList.toggle('active', item === button);
      });
      renderAb();
    });
  });
  renderAb();

  /* ---------- 测试耗时与命令日志：状态 + 阶段筛选 + 分页 ---------- */
  var logFilter = 'all';
  var logPhaseFilter = 'all';
  var logRows = Array.prototype.slice.call(document.querySelectorAll('.log-item'));
  var logEmpty = document.getElementById('logEmpty');
  var logPhaseSelect = document.getElementById('logPhaseFilter');
  var LOG_OK = ['ok', 'passed'];
  var LOG_PROBLEM = ['failed', 'timeout', 'error', 'stopped'];
  function logGroup(row) {
    var status = row.getAttribute('data-log-status') || '';
    if (LOG_OK.indexOf(status) !== -1) { return 'ok'; }
    if (LOG_PROBLEM.indexOf(status) !== -1) { return 'problem'; }
    if (status === 'running') { return 'running'; }
    if (status === 'skipped') { return 'skipped'; }
    return 'other';
  }
  function logMatch(row) {
    var groupMatch = logFilter === 'all' || logFilter === logGroup(row);
    var phaseMatch = logPhaseFilter === 'all' || row.getAttribute('data-log-phase') === logPhaseFilter;
    return groupMatch && phaseMatch;
  }
  function updateLogEmpty() {
    if (logEmpty) { logEmpty.classList.toggle('visible', logRows.filter(logMatch).length === 0); }
  }
  var logPagination = initPagination({ rows: '.log-item', pageSize: 'logPageSize', previous: 'logPrev', next: 'logNext', rangeStart: 'logRangeStart', rangeEnd: 'logRangeEnd', indicator: 'logIndicator', total: 'logTotal', match: logMatch });
  Array.prototype.forEach.call(document.querySelectorAll('#logFilter .filter-button'), function (button) {
    button.addEventListener('click', function () {
      logFilter = button.getAttribute('data-log-filter');
      Array.prototype.forEach.call(document.querySelectorAll('#logFilter .filter-button'), function (item) {
        item.classList.toggle('active', item === button);
      });
      if (logPagination) { logPagination.reset(); }
      updateLogEmpty();
    });
  });
  if (logPhaseSelect) {
    logPhaseSelect.addEventListener('change', function () {
      logPhaseFilter = logPhaseSelect.value;
      if (logPagination) { logPagination.reset(); }
      updateLogEmpty();
    });
  }
  updateLogEmpty();

  /* ---------- 证据中心：状态筛选 + 关键词搜索 + 分页 ---------- */
  var evidenceSearch = document.getElementById('evidenceSearch');
  var evidenceRows = Array.prototype.slice.call(document.querySelectorAll('.evidence-row'));
  var evidenceEmpty = document.getElementById('evidenceEmpty');
  var evidenceFilter = 'all';
  function evidenceMatch(row) {
    var query = evidenceSearch ? evidenceSearch.value.trim().toLowerCase() : '';
    var textMatch = !query || (row.getAttribute('data-evidence-text') || '').indexOf(query) !== -1;
    var stateMatch = evidenceFilter === 'all' || row.getAttribute('data-evidence-state') === evidenceFilter;
    return textMatch && stateMatch;
  }
  function updateEvidenceEmpty() {
    if (evidenceEmpty) { evidenceEmpty.classList.toggle('visible', evidenceRows.filter(evidenceMatch).length === 0); }
  }
  var evidencePagination = initPagination({ rows: '.evidence-row', pageSize: 'evidencePageSize', previous: 'evidencePrev', next: 'evidenceNext', rangeStart: 'evidenceRangeStart', rangeEnd: 'evidenceRangeEnd', indicator: 'evidenceIndicator', total: 'evidenceTotal', match: evidenceMatch });
  if (evidenceSearch) {
    evidenceSearch.addEventListener('input', function () {
      if (evidencePagination) { evidencePagination.reset(); }
      updateEvidenceEmpty();
    });
  }
  Array.prototype.forEach.call(document.querySelectorAll('#evidenceFilter .filter-button'), function (button) {
    button.addEventListener('click', function () {
      evidenceFilter = button.getAttribute('data-evidence-filter');
      Array.prototype.forEach.call(document.querySelectorAll('#evidenceFilter .filter-button'), function (item) {
        item.classList.toggle('active', item === button);
      });
      if (evidencePagination) { evidencePagination.reset(); }
      updateEvidenceEmpty();
    });
  });
  updateEvidenceEmpty();

  /* ---------- 问题清单：按严重程度筛 + 搜索 ---------- */
  /* 问题清单的筛选按钮**只认 6.3 那一组** —— 页面里 0.3 与 6.2 也各有一套
     .filter-button，按类名整页取会把它们当成问题清单的档位，点一下就把清单筛空。 */
  var filterButtons = Array.prototype.slice.call(document.querySelectorAll('#issueFilter .filter-button'));
  var findings = Array.prototype.slice.call(document.querySelectorAll('.finding'));
  var searchInput = document.getElementById('issueSearch');
  var issuePageSize = document.getElementById('issuePageSize');
  var issuePrev = document.getElementById('issuePrev');
  var issueNext = document.getElementById('issueNext');
  var activeFilter = 'all';
  var issuePage = 1;

  function renderIssues() {
    var query = searchInput ? searchInput.value.trim().toLowerCase() : '';
    var matches = findings.filter(function (item) {
      var severityMatch = activeFilter === 'all' || item.getAttribute('data-severity') === activeFilter;
      var searchMatch = !query || item.textContent.toLowerCase().indexOf(query) !== -1;
      return severityMatch && searchMatch;
    });
    var size = Number(issuePageSize.value);
    var pageCount = Math.max(1, Math.ceil(matches.length / size));
    issuePage = Math.min(issuePage, pageCount);
    var start = (issuePage - 1) * size;
    var end = Math.min(start + size, matches.length);
    findings.forEach(function (item) { item.hidden = true; });
    matches.slice(start, end).forEach(function (item) { item.hidden = false; });
    document.getElementById('visibleCount').textContent = '匹配 ' + matches.length + ' / ' + findings.length + ' 条问题';
    document.getElementById('issueRangeStart').textContent = matches.length ? start + 1 : 0;
    document.getElementById('issueRangeEnd').textContent = end;
    document.getElementById('issueIndicator').textContent = issuePage + ' / ' + pageCount + ' 页';
    issuePrev.disabled = issuePage === 1;
    issueNext.disabled = issuePage === pageCount;
    document.getElementById('emptyState').classList.toggle('visible', matches.length === 0);
  }

  function applyFilters() {
    issuePage = 1;
    renderIssues();
  }

  filterButtons.forEach(function (button) {
    button.addEventListener('click', function () {
      activeFilter = button.getAttribute('data-filter');
      filterButtons.forEach(function (item) { item.classList.toggle('active', item === button); });
      applyFilters();
    });
  });
  if (searchInput) searchInput.addEventListener('input', applyFilters);
  if (issuePageSize) issuePageSize.addEventListener('change', applyFilters);
  if (issuePrev) issuePrev.addEventListener('click', function () { if (issuePage > 1) { issuePage--; renderIssues(); } });
  if (issueNext) issueNext.addEventListener('click', function () {
    if (!issueNext.disabled) { issuePage++; renderIssues(); }
  });
  renderIssues();

  /* ---------- 跳到具体那条问题 ---------- */
  /* 「阻断及风险关注问题」与正文里的问题链接都带 data-issue —— 处理方式一样。 */
  Array.prototype.forEach.call(document.querySelectorAll('a[data-issue]'), function (link) {
    link.addEventListener('click', function (event) {
      event.preventDefault();
      /* 目标问题可能被筛掉或翻到别的页 —— 先把筛选清干净，再把它翻到可见 */
      activeFilter = 'all';
      if (searchInput) searchInput.value = '';
      filterButtons.forEach(function (item) {
        item.classList.toggle('active', item.getAttribute('data-filter') === 'all');
      });
      issuePage = 1;
      renderIssues();
      var target = document.getElementById('issue-' + link.getAttribute('data-issue'));
      if (!target) return;
      var size = Number(issuePageSize.value);
      var index = findings.indexOf(target);
      if (index >= 0) {
        var pageCount = Math.max(1, Math.ceil(findings.length / size));
        issuePage = Math.min(pageCount, Math.floor(index / size) + 1);
        renderIssues();
      }
      if (typeof target.scrollIntoView === 'function') {
        target.scrollIntoView({ behavior: 'instant', block: 'center' });
      }
      window.location.hash = '#issue-' + link.getAttribute('data-issue');
      target.open = true;
    });
  });

  /* ---------- 截图证据：点开放大（灯箱） ---------- */
  /* 截图已经直接嵌在页面里；点一下看大图，点背景 / ESC / 关闭按钮收起。 */
  var lightbox = document.createElement('div');
  lightbox.className = 'lightbox';
  lightbox.setAttribute('role', 'dialog');
  lightbox.setAttribute('aria-label', '截图放大');
  lightbox.innerHTML = '<button class="lightbox-close" type="button" aria-label="关闭">×</button>'
    + '<img alt=""><div class="lightbox-cap"></div>';
  document.body.appendChild(lightbox);
  var lightboxImage = lightbox.querySelector('img');
  var lightboxCaption = lightbox.querySelector('.lightbox-cap');
  function closeLightbox() {
    lightbox.classList.remove('open');
    if (lightboxImage) { lightboxImage.removeAttribute('src'); }
  }
  function openLightbox(source) {
    if (!lightboxImage) return;
    lightboxImage.setAttribute('src', source);
    var caption = lightboxCaption;
    if (caption) { caption.textContent = source; }
    lightbox.classList.add('open');
  }
  lightbox.addEventListener('click', function (event) {
    if (event.target === lightbox || event.target.classList.contains('lightbox-close')) {
      closeLightbox();
    }
  });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') { closeLightbox(); }
  });
  Array.prototype.forEach.call(document.querySelectorAll('.shot'), function (link) {
    link.addEventListener('click', function (event) {
      event.preventDefault();
      var image = link.querySelector('img');
      var source = image ? image.getAttribute('src') : link.getAttribute('href');
      if (source) { openLightbox(source); }
    });
  });
})();
"""


# ── 篇 / 章 / 小节 ────────────────────────────────────────────────────────
#
# **小节号 → 富组件** —— 有组件的小节，组件**替代**它的 Markdown 正文
# （同一件事在页面上只出现一次）。
_SECTION_WIDGETS = {
    "0.1": [lambda view: _hero_block(view.get("hero") or {})],
    "0.2": [_metric_grid],
    "0.3": [_attention_panel],
    "0.4": [_verification_table, _test_cases_panel],
    "0.6": [_browser_case_block],
    # **0.7 Test 节点执行情况** —— 交付速览篇的最后一节：
    # 五个 Test 节点跑了哪些、跳过了哪些，读者在速览里就能看到。
    "0.7": [_test_nodes_panel],
    "2.1": [_requirements_block],
    "5.1": [lambda view: _changes_block(view, "added")],
    "5.2": [lambda view: _changes_block(view, "modified")],
    "5.4": [lambda view: _changes_block(view, "removed")],
    "5.5": [_entry_block],
    "6.1": [_rules_overview_panel],
    "6.2": [_dimension_block],
    "6.3": [_issue_block],
    "11.3": [_evidence_index_block],
    "11.4": [_stages_panel, _timeline_panel, _readiness_panel],
}

_AFTER_SECTION_WIDGETS = {
    "12.2": [_ab_panel],
}


def _sec_anchor(no):
    """小节号 → 页面锚点（``0.1`` → ``sec-0-1``）。"""
    return "sec-" + (no or "").replace(".", "-").strip().lower()


def _chapter_head(chapter):
    """章头 —— 章号与章名。

    **不挂「自动产出 / 需新增能力」徽章** —— 那是开发口径的分类，
    读者要的是这章写了什么。覆盖不到的地方由「本轮未覆盖」标记说。

    **章头下面没有导语** —— 「结论先行，一页决定能不能收。」这类口号
    已经从报告里拿掉；要说的话，让正文自己说。
    """
    return ('<div class="chapter-head"><span class="chapter-no">%s</span>'
            '<h3 class="chapter-title">%s</h3></div>'
            % (_escape(chapter.get("no") or ""), _escape(chapter.get("title") or "")))


def _section_block(view, section):
    """一个小节 —— 标题 + （富组件 或 Markdown 正文）。"""
    parts = ['<div class="md-sec" id="%s">' % _sec_anchor(section.get("no"))]
    gap = ""
    if section.get("gap"):
        gap = '<span class="gap-badge">本轮未覆盖</span>'
    exclaim = ""
    if (section.get("no") or "") == "6.2":
        exclaim = ('<span class="sec-exclaim" title="%s">!</span>'
                   % _escape(_dimension_explain(view)))
    parts.append('<div class="md-sec-head"><span class="md-sec-no">%s</span>'
                 '<span class="md-sec-title">%s</span>%s%s</div>'
                 % (_escape(section.get("no") or ""),
                    _escape(section.get("title") or ""), exclaim, gap))
    widgets = _SECTION_WIDGETS.get(section.get("no") or "")
    if widgets:
        for widget in widgets:
            parts.append(widget(view))
    else:
        body = section.get("markdown") or ""
        if body.strip():
            parts.append('<div class="md-body">%s</div>' % _md_to_html(body, _feature_dir(view)))
    for widget in _AFTER_SECTION_WIDGETS.get(section.get("no") or "") or []:
        parts.append(widget(view))
    parts.append("</div>")
    return "\n".join(parts)


def _chapter_block(view, chapter):
    """一章 —— 章头 + 各小节。"""
    parts = ['<section class="chapter" id="%s">' % _anchor(chapter.get("no"))]
    parts.append(_chapter_head(chapter))
    for section in chapter.get("sections") or []:
        parts.append(_section_block(view, section))
    for section in chapter.get("subsections") or []:
        parts.append(_section_block(view, section))
    parts.append("</section>")
    return "\n".join(parts)


def _part_overview(part):
    """篇级总览 —— **每章一句话**，句句取自该章正文（不另写）。

    句尾标出来源小节号 —— 读者知道这是某一节的结论，不是整章的完整判定。
    """
    rows = []
    for chapter in part.get("chapters") or []:
        headline = chapter.get("headline") or {}
        text = headline.get("text") or ""
        if not text:
            continue
        source = headline.get("from") or ""
        rows.append(
            '<li><span class="po-no">%s</span>'
            '<span class="po-title">%s</span>'
            '<span class="po-text">%s</span>'
            '<span class="po-from">%s</span></li>'
            % (_escape(chapter.get("no") or ""),
               _escape(chapter.get("title") or ""),
               _md_inline(text),
               ("（%s）" % _escape(source)) if source else ""))
    if not rows:
        return ""
    return ('<div class="part-overview"><div class="part-overview-title">本篇总览</div>'
            '<ul class="part-overview-list">%s</ul></div>' % "".join(rows))


def _part_block(view, part):
    """一篇 —— 篇头 + 篇级总览 + 各章。"""
    parts = ['<section class="section part" id="%s">' % _anchor(part.get("no"))]
    parts.append('<div class="part-head">')
    parts.append('<span class="part-no">%s</span>' % _escape(part.get("no") or ""))
    parts.append("<h2>%s</h2>" % _escape(part.get("title") or ""))
    if part.get("desc"):
        parts.append('<span class="part-desc">%s</span>' % _escape(part["desc"]))
    parts.append("</div>")
    if part.get("lead"):
        parts.append('<div class="part-lead">%s</div>' % _escape(part["lead"]))
    # **PART 00 不加篇级总览** —— 它本身就是全局结论，再总结一遍是重复。
    if (part.get("no") or "") != "PART 00":
        overview = _part_overview(part)
        if overview:
            parts.append(overview)
    for chapter in part.get("chapters") or []:
        parts.append(_chapter_block(view, chapter))
    parts.append("</section>")
    return "\n".join(parts)


# ── 组装整页 ─────────────────────────────────────────────────────────────


def render_page(view, feature_id, full_markdown="", run_id="", fingerprint="", generated_at=""):
    """渲染交付总览页（自包含 HTML）。

    **页面按「篇 → 章 → 小节」组织** —— 结构来自交付模型的 ``outline``，
    与落盘的 Markdown 同源，不会出现"页面一套、文档另一套"。
    """
    parts = []
    parts.append("<!doctype html>")
    parts.append('<html lang="zh-CN"><head><meta charset="utf-8">')
    parts.append('<meta name="viewport" content="width=device-width,initial-scale=1">')
    parts.append("<title>交付总览 · %s</title>" % _escape(feature_id or ""))
    parts.append("<style>%s</style>" % _CSS)
    parts.append("</head><body>")
    parts.append('<a class="skip-link" href="#main">跳到报告正文</a>')
    parts.append(_icon_block())
    parts.append(_sidebar(view))
    parts.append('<div class="workspace">')
    parts.append(_topbar(feature_id))
    parts.append('<div class="report-stale" id="reportStaleBanner" role="status">'
                 '<span>报告输入内容已变化，正在自动刷新；若页面未更新，请手动刷新。</span>'
                 '<button class="button" id="reloadReportButton" type="button">立即刷新</button></div>')
    parts.append('<main class="main" id="main">')
    for part in view.get("outline") or []:
        parts.append(_part_block(view, part))
    parts.append(_footer(view))
    parts.append("</main>")
    parts.append("</div>")
    parts.append("<script>window.__REPORT_FEATURE_ID__ = %s;</script>"
                 % _js_string(feature_id or ""))
    parts.append("<script>window.__REPORT_RUN_ID__ = %s;</script>"
                 % _js_string(run_id or ""))
    parts.append("<script>window.__REPORT_FINGERPRINT__ = %s;</script>"
                 % _js_string(fingerprint or ""))
    parts.append("<script>window.__REPORT_GENERATED_AT__ = %s;</script>"
                 % _js_string(generated_at or ""))
    parts.append("<script>window.__REPORT_FULL_MARKDOWN__ = %s;</script>"
                 % _js_string(full_markdown or ""))
    parts.append("<script>%s</script>" % _JS)
    parts.append("</body></html>")
    return "\n".join(parts)


def _js_string(text):
    """把一段文本变成 JS 字面量（安全转义）。"""
    import json
    return json.dumps(to_text(text), ensure_ascii=False)
