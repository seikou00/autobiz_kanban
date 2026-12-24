# -*- coding: utf-8 -*-
"""**统一冒烟入口** —— 一条命令跑完所有冒烟脚本。

**为什么要它**：仓库里原本有 19 个冒烟脚本，各自跑法不同、退出码口径也不一
（``smoke_summary_report.py`` 甚至不返回退出码），没有统一入口就没法拿它们
当回归网 —— 每次改动都要靠人肉回忆「该跑哪几个」。

**设计要点**：

- **用子进程跑，不 import** —— ``smoke_launch_overrides.py`` 在模块顶层就执行
  并 ``sys.exit``，import 会直接把本进程带走；子进程还能隔离各脚本改
  ``sys.path`` 与环境变量的副作用。
- **分类**：

  =============== ====================================================
  ``kind``        含义
  =============== ====================================================
  ``core``        无外部依赖，默认必跑
  ``env``         需要外部环境（真实服务 / 真实项目 / 密文夹具），默认跳过
  ``manual``      顶层执行或需要人工准备，**不纳入自动跑**
  =============== ====================================================

**跑法**::

    py -3 scripts/run_smoke.py --list          # 只列注册表
    py -3 scripts/run_smoke.py                 # 跑 core 集合
    py -3 scripts/run_smoke.py --with-env      # 连 env 一起跑
    py -3 scripts/run_smoke.py --only smoke_test_node_issues
    py -3 scripts/run_smoke.py --skip smoke_encoding

**退出码**：有脚本失败 → 1；注册表里有不认识的脚本名 → 2；全部通过 → 0。
"""

from __future__ import print_function

import argparse
import os
import subprocess
import sys
import threading
import time

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(PLUGIN_ROOT, "scripts")

CORE = "core"
ENV = "env"
MANUAL = "manual"

KIND_LABELS = {
    CORE: u"默认必跑",
    ENV: u"需外部环境",
    MANUAL: u"人工准备，不自动跑",
}

# ── 场景注册表 ────────────────────────────────────────────────────────────
#
# 新增冒烟脚本时，在这里登记一条；没登记的脚本不会被跑（避免漏跑也要避免
# 误跑需要外部环境的脚本）。
REGISTRY = [
    # ── core：无外部依赖 ──
    {"name": "smoke_test_node_issues", "kind": CORE,
     "note": u"测试节点门禁：页面步骤 / 枚举口径 / 版本回归测试参数 / 豁免 / 探针矛盾"},
    {"name": "smoke_stop_service_order", "kind": CORE,
     "note": u"服务启停顺序与在看门狗"},
    {"name": "smoke_data_and_shot", "kind": CORE,
     "note": u"数据项状态与截图契约"},
    {"name": "smoke_evidence_and_coverage", "kind": CORE,
     "note": u"证据台账与覆盖率口径"},
    {"name": "smoke_test_artifacts", "kind": CORE,
     "note": u"测试产物落盘（报告页 / 测试方案 / 未执行用例）"},
    {"name": "smoke_delivery_section", "kind": CORE,
     "note": u"收尾总结进报告页与缺口消除"},
    {"name": "smoke_encoding", "kind": CORE,
     "note": u"编码与控制台输出"},
    {"name": "smoke_impact_analysis", "kind": CORE,
     "note": u"影响分析真跑（后端改接口 → 前端反查）"},
    {"name": "smoke_shot_version", "kind": CORE,
     "note": u"截图与被测代码版本对齐"},
    {"name": "smoke_watchdog_function", "kind": CORE,
     "note": u"看门狗函数行为"},
    {"name": "smoke_watchdog_window", "kind": CORE,
     "note": u"看门狗窗口枚举"},
    {"name": "smoke_summary_report", "kind": CORE,
     "note": u"报告页「各阶段总结」面板与缺口显示"},

    # ── env：需要外部环境，默认跳过 ──
    {"name": "smoke_console_codepage", "kind": ENV,
     "note": u"控制台代码页（仅 Windows）"},
    {"name": "smoke_console_real", "kind": ENV,
     "note": u"真实控制台（仅 Windows）"},
    {"name": "smoke_gmssl_crosscheck", "kind": ENV,
     "note": u"gmssl 交叉核对（无 gmssl 则跳过）"},
    {"name": "smoke_runtime_config", "kind": ENV,
     "note": u"运行时配置（需 AUTODEV_SMOKE_PROJECT 下的 pom.xml）"},
    {"name": "smoke_real_scenario", "kind": ENV,
     "note": u"真实场景（会真跑一次检视）"},
    {"name": "smoke_beecrypt_errors", "kind": ENV,
     "note": u"密文错误分支（需密文夹具）"},

    # ── manual：顶层执行或需人工准备 ──
    {"name": "smoke_launch_overrides", "kind": MANUAL,
     "note": u"启动覆盖（模块顶层执行并 sys.exit，不纳入自动跑）"},
]

DEFAULT_TIMEOUT = 900


def _script_path(name):
    return os.path.join(SCRIPTS_DIR, name + ".py")


def _decode(raw):
    """子进程输出解码 —— 中文环境下可能是 UTF-8 也可能是 GBK。"""
    if not raw:
        return u""
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _tail(text, count=2):
    rows = [row.rstrip() for row in (text or u"").splitlines() if row.strip()]
    return rows[-count:]


def _run_script(path, timeout=DEFAULT_TIMEOUT):
    """跑一个冒烟脚本 → ``(退出码, 输出文本, 是否超时, 耗时秒)``。

    **不用 ``subprocess.run``** —— 那是 Python 3.5+ 才有的，仓库里 hook 脚本
    要求 2.7 双兼容，这里也跟着来（``Popen`` + 轮询在两个版本都能用）。

    **输出要边跑边读** —— 等进程结束再 ``read()`` 的话，脚本输出超过管道缓冲区
    （Windows 上约 4 KB）就会**两边互等**，谁也走不动。拿一个后台线程把
    stdout 抽干，管道才一直是空的。
    """
    started = time.time()
    try:
        proc = subprocess.Popen([sys.executable, path],
                                stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                                cwd=PLUGIN_ROOT)
    except Exception as error:
        return -1, u"启动失败：%s" % error, False, 0.0

    chunks = []

    def _drain():
        try:
            while True:
                part = proc.stdout.read(4096)
                if not part:
                    break
                chunks.append(part)
        except Exception:
            pass

    reader = threading.Thread(target=_drain)
    reader.daemon = True
    reader.start()

    deadline = (time.time() + timeout) if timeout else None
    timed_out = False
    while proc.poll() is None:
        if deadline is not None and time.time() > deadline:
            timed_out = True
            proc.kill()
            break
        time.sleep(0.05)

    reader.join(timeout=10)
    try:
        proc.stdout.close()
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass

    raw = b"".join(chunks)
    code = proc.returncode
    if timed_out:
        code = -1
    elapsed = time.time() - started
    text = _decode(raw)
    if timed_out:
        text = text + u"\n[超时] 超过 %s 秒未结束，已终止。" % timeout
    return code, text, timed_out, elapsed


def _print_result(item, code, text, elapsed):
    if code == 0:
        mark = u"[ OK ]"
    else:
        mark = u"[ !! ]"
    print(u"%s %-34s %6.1fs  退出码 %s"
          % (mark, item["name"], elapsed, code))
    for line in _tail(text):
        print(u"        %s" % line)


def _print_list(items):
    print(u"冒烟注册表（%d 项）：" % len(items))
    for item in items:
        print(u"  %-34s %-7s %s"
              % (item["name"], item["kind"], item["note"]))
    print(u"")
    print(u"说明：core 默认跑；env 需要 --with-env；manual 不自动跑。")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=u"统一冒烟入口：跑完所有登记的冒烟脚本并汇总")
    parser.add_argument(u"--list", action="store_true",
                        help=u"只列注册表，不执行")
    parser.add_argument(u"--only", action="append", default=[],
                        help=u"只跑指定脚本（可重复）")
    parser.add_argument(u"--skip", action="append", default=[],
                        help=u"跳过指定脚本（可重复）")
    parser.add_argument(u"--with-env", action="store_true",
                        help=u"连需要外部环境的脚本一起跑")
    parser.add_argument(u"--timeout", type=int, default=DEFAULT_TIMEOUT,
                        help=u"单个脚本超时秒数，0 表示不限（默认 %d）"
                             % DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)

    known = dict((item["name"], item) for item in REGISTRY)

    unknown = [name for name in list(args.only) + list(args.skip)
               if name not in known]
    if unknown:
        print(u"注册表里没有这些脚本：%s" % u"、".join(sorted(set(unknown))))
        print(u"先跑 `py -3 scripts/run_smoke.py --list` 看有哪些。")
        return 2

    if args.list:
        _print_list(REGISTRY)
        return 0

    if args.only:
        selected = [known[name] for name in args.only]
    else:
        kinds = [CORE, ENV] if args.with_env else [CORE]
        selected = [item for item in REGISTRY if item["kind"] in kinds]

    skip = set(args.skip)
    selected = [item for item in selected if item["name"] not in skip]

    if not selected:
        print(u"没有要跑的脚本。")
        return 0

    print(u"=== 冒烟回归（%d 个脚本）===" % len(selected))
    print(u"")

    passed = []
    failed = []
    skipped = []

    for item in selected:
        if item["kind"] == MANUAL:
            skipped.append(item["name"])
            print(u"[SKIP] %-34s %s（%s）"
                  % (item["name"], item["kind"], item["note"]))
            continue
        code, text, _timed_out, elapsed = _run_script(
            _script_path(item["name"]), timeout=args.timeout)
        _print_result(item, code, text, elapsed)
        if code == 0:
            passed.append(item["name"])
        else:
            failed.append(item["name"])
        print(u"")

    print(u"通过 %d 个 / 失败 %d 个 / 跳过 %d 个"
          % (len(passed), len(failed), len(skipped)))
    if failed:
        print(u"失败：%s" % u"、".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
