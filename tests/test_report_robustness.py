# -*- coding: utf-8 -*-
"""**报告页渲染的健壮性** —— 标量耗时不再让整轮白跑。

**为什么要有这个文件** —— 现场跑出来的事故：``review/evidence/differential-test.json``
里 ``comparisons[].oldMs`` 被写成**数字**（18）而不是**列表**，报告页渲染时
``'int' object is not iterable`` 抛出去，整轮 280 秒白跑，
只有 review.json / summary.json 落盘，报告页与交付产物没有。

**跑法**::

    python -m unittest tests.test_report_robustness -v
"""

import os
import sys
import unittest

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

from board_core.review import overview  # noqa: E402


class MsListTests(unittest.TestCase):
    def test_scalar_becomes_single_element_list(self):
        self.assertEqual(overview._ms_list(18), [18.0])

    def test_list_is_kept(self):
        self.assertEqual(overview._ms_list([1, 2]), [1.0, 2.0])

    def test_none_and_empty_give_empty_list(self):
        self.assertEqual(overview._ms_list(None), [])
        self.assertEqual(overview._ms_list([]), [])

    def test_non_numeric_items_are_dropped(self):
        self.assertEqual(overview._ms_list([1, "x", None]), [1.0])

    def test_garbage_does_not_raise(self):
        self.assertEqual(overview._ms_list("abc"), [])
        self.assertEqual(overview._ms_list({"a": 1}), [])


if __name__ == "__main__":
    unittest.main()
