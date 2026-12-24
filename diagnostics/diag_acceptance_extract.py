# -*- coding: utf-8 -*-
"""验收标准抽取：``>`` 引用列表能不能抽出来（事故现场口径）。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import delivery  # noqa: E402

PRD_QUOTE = u"""# 支行分析报告优化

##### FR1: 报告话术

> 同组机构为 3 家时，报告按新话术输出
> - 客群指标按月日均口径
> orgId=755 的行也要覆盖

##### FR2: 另一条

> 第二条引用
"""

PRD_TABLE = u"""# PRD

##### FR1: 名称

###### 验收标准

| 编号 | 验收标准 | 说明 |
| --- | --- | --- |
| 1 | 系统应支持登录 | — |
"""

PRD_LIST = u"""# PRD

##### FR1: 名称

###### 验收标准

- 系统应支持登录
- 系统应支持登出
"""

failures = []


def check(label, got, expect_count):
    if len(got) != expect_count:
        failures.append(u"%s：期望 %d 条，实际 %d 条 → %r" % (
            label, expect_count, len(got), got))
        print(u"[FAIL] %s" % failures[-1])
    else:
        print(u"[ ok ] %s → %d 条：%r" % (
            label, len(got), [item["text"] for item in got]))


items = delivery.extract_acceptance_criteria(PRD_QUOTE)
check(u"引用块（无验收标准小节）", items, 4)
if items and items[0].get("source") != "FR1":
    failures.append(u"引用块没归到 FR1：%r" % items[0])
    print(u"[FAIL] %s" % failures[-1])

items = delivery.extract_acceptance_criteria(PRD_TABLE)
check(u"表格", items, 1)

items = delivery.extract_acceptance_criteria(PRD_LIST)
check(u"列表", items, 2)

items = delivery.extract_acceptance_criteria(u"# PRD\n\n没有验收标准\n")
check(u"什么都没有", items, 0)

print(u"\n%s" % (u"全部通过" if not failures else u"有 %d 项失败" % len(failures)))
sys.exit(1 if failures else 0)
