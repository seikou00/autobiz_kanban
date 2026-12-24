# -*- coding: utf-8 -*-
"""前端性能与资源规范（脚本规则包）。

**口径来自** ``hook_scripts/performance_checker.py`` —— 团队自己的前端
性能编码规范检测脚本，7 条核心规则：

- FRONT-RULE001 定时器中直接触发 API 请求；
- FRONT-RULE002 资源使用后未显式清除；
- FRONT-RULE003 循环中注册定时器 / 事件 / WebSocket；
- FRONT-RULE004 高频事件未节流 / 防抖；
- FRONT-RULE005 组件卸载时未清理副作用；
- FRONT-RULE006 轮询缺少退避和可见性感知；
- FRONT-RULE007 相同参数 API 重复调用。

**归入「架构复杂度」维度** —— 这些不是"写得丑"，是**结构层面的负担**：
资源没清、循环里注册监听、轮询不退避，改一次就还一次。

只用标准库，**要求 Python 3.7+**。
"""

from .. import hookbridge

RULE_ID = "frontend-performance"
RULE_NAME = "前端性能与资源规范"
GROUP = {"id": "common", "name": "通用规则"}
CATEGORY = {"id": "frontend-performance", "name": "前端性能与资源规范"}
APPLIES_TO = ["**/*.js", "**/*.jsx", "**/*.ts", "**/*.tsx", "**/*.vue",
              "**/*.mjs", "**/*.cjs"]

#: 检视维度（见 ``dimensions.py``）—— 结构层面的负担，归架构复杂度。
DIMENSION = "architecture-complexity"

#: 脚本自己标的风险等级 → 插件的严重度。
SEVERITY_BY_RISK = {
    "高风险": "high",
    "中风险": "medium",
    "低风险": "low",
}

CHECKS = [
    {"id": "front-rule001", "name": "定时器中直接触发 API 请求",
     "description": "禁止在 setInterval / setTimeout / requestAnimationFrame "
                    "回调中直接触发 API 请求或调用浏览器 API。"},
    {"id": "front-rule002", "name": "资源使用后未显式清除",
     "description": "setInterval、setTimeout、addEventListener、WebSocket、"
                    "URL.createObjectURL、Web Worker 使用完成后必须显式清除。"},
    {"id": "front-rule003", "name": "循环中注册定时器 / 事件 / WebSocket",
     "description": "禁止在循环里注册定时器、事件监听、WebSocket。"},
    {"id": "front-rule004", "name": "高频事件未节流 / 防抖",
     "description": "resize、scroll、mousemove 这类 window 事件监听需要防抖或节流。"},
    {"id": "front-rule005", "name": "组件卸载时未清理副作用",
     "description": "组件卸载时必须清理定时器、事件监听、WebSocket、未完成请求等副作用。"},
    {"id": "front-rule006", "name": "轮询缺少退避和可见性感知",
     "description": "轮询逻辑必须监听页面可见性，不可见时暂停；失败时指数退避。"},
    {"id": "front-rule007", "name": "相同参数 API 重复调用",
     "description": "相同参数的 API 在短时间内重复调用必须做去重或合并。"},
]


def scan(file_path, content, changed_lines=None):
    """检查一个前端文件里的性能与资源问题。"""
    findings = []
    for item in hookbridge.run_frontend(content):
        rule_id = str(item.get("rule_id") or "").strip().lower()
        severity = SEVERITY_BY_RISK.get(str(item.get("risk") or "").strip(), "medium")
        snippet = str(item.get("snippet") or "").strip()
        detail = str(item.get("detail") or "").strip()
        line = item.get("line")
        if line is None:
            line = hookbridge.locate_line(content, snippet)
        findings.append({
            "severity": severity,
            "category": "performance",
            "checkId": rule_id or "front-rule",
            "title": str(item.get("title") or "").strip() or "前端性能规范违规",
            "line": line,
            "evidence": snippet,
            "detail": detail,
            "suggestion": "按《前端性能编码规范》处理：" + (
                str(item.get("desc") or "").strip()
                or "清理副作用、收敛高频回调、给轮询加退避与可见性感知。"),
            "tags": ["frontend", rule_id or "performance"],
        })
    return findings
