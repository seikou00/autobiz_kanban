#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**临时配置的受控改写与还原** —— 别再手工 ``git checkout HEAD -- <配置>``。

**什么时候跑**：测试阶段确实要临时放宽认证/签名/代理配置时（**先拿到用户明确授权**），
以及跑完测试收尾时。

它解决的是这两件事：

1. **还原基准取错** —— 手工还原常用 ``HEAD`` 版本或「加白名单之前」的旧备份，
   一覆盖就把工作区里没提交的改动（比如刚加的白名单）一起还原掉，服务随后一直
   401。这里 ``apply`` 先把**当前工作区**文件快照到仓库外，``restore`` 只写回这份
   快照；文件在临时改动之后又被改过，就**拒绝覆盖**，不静默丢改动。
2. **记录对不上** —— ``review/temporary-config.json`` 由脚本生成
   （``authorized/approvedBy/approvedAt/reason/status/changes``），并写
   ``beforeSha256/afterSha256/restoredSha256/beforeBackup``；
   ``evidence_check.py`` 按 ``restoredSha256`` 逐文件重算校验。

## 用法

```bash
# 1. 写入临时内容（快照 = 当前工作区文件，备份放仓库外）
python "<插件根目录>/hooks/temporary_config.py" apply --feature "<特性名>" \
    --file src/main/resources/application.yml --new-content-file /tmp/app.tmp.yml \
    --approved-by "张三" --reason "联调环境签名证书未就绪，临时按 token 校验"

# 2. 文件已经手工改过了 → 补登记（必须给改动前的备份，不能用 HEAD 冒充）
python "<插件根目录>/hooks/temporary_config.py" apply --feature "<特性名>" \
    --file src/main/resources/application.yml --before-file /tmp/app.before.yml \
    --approved-by "张三" --reason "同上"

# 3. 收尾还原
python "<插件根目录>/hooks/temporary_config.py" restore --feature "<特性名>"

# 4. 用户又在临时改动上加了东西 → 先合并，再用 --reconciled 交回
python "<插件根目录>/hooks/temporary_config.py" restore --feature "<特性名>" \
    --reconciled src/main/resources/application.yml=/tmp/app.merged.yml

# 5. 看一眼当前记录与门禁判定
python "<插件根目录>/hooks/temporary_config.py" status --feature "<特性名>"
```

退出码：**0 = 动作成功/已还原**；**1 = 拒绝执行或还原失败**（按输出处理）。

只用标准库，**要求 Python 3.7+**。
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import tempconfig  # noqa: E402
from board_core.review import testscope  # noqa: E402

COMMANDS = ("apply", "restore", "status")


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {
        "command": "", "feature": "", "project_dir": "", "repo": "",
        "backup_dir": "", "approved_by": "", "reason": "", "approved_at": "",
        "changes": [], "reconciled": [], "only": [],
    }
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in COMMANDS and not parsed["command"]:
            parsed["command"] = token
            index += 1
            continue
        if token == "--file" and index + 1 < len(argv):
            parsed["changes"].append({"file": argv[index + 1].strip()})
            index += 2
            continue
        if token in ("--new-content", "--new-content-file", "--before-file",
                     "--before-sha256") and index + 1 < len(argv):
            key = {"--new-content": "newContent",
                   "--new-content-file": "newContentFile",
                   "--before-file": "beforeFile",
                   "--before-sha256": "beforeSha256"}[token]
            if not parsed["changes"]:
                parsed.setdefault("errors", []).append(u"%s 必须跟在 --file 后面" % token)
            else:
                parsed["changes"][-1][key] = argv[index + 1]
            index += 2
            continue
        if token == "--reconciled" and index + 1 < len(argv):
            raw = argv[index + 1].strip()
            target, _sep, path = raw.partition("=")
            parsed["reconciled"].append((target.strip(), path.strip()))
            index += 2
            continue
        if token in ("--only", "--file-only") and index + 1 < len(argv):
            parsed["only"].append(argv[index + 1].strip())
            index += 2
            continue
        if token == "--feature" and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--project-dir", "--project") and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--repo" and index + 1 < len(argv):
            parsed["repo"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--backup-dir" and index + 1 < len(argv):
            parsed["backup_dir"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--approved-by" and index + 1 < len(argv):
            parsed["approved_by"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--approved-at" and index + 1 < len(argv):
            parsed["approved_at"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--reason" and index + 1 < len(argv):
            parsed["reason"] = argv[index + 1].strip()
            index += 2
            continue
        index += 1
    return parsed


def resolve_project_dir(args):
    """项目目录（``--project-dir`` → ``PROJECT_DIR`` → ``PLUGIN_WORKSPACE``）。"""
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


def resolve_repo(args, feature_dir):
    """代码仓库根 —— ``--repo`` 优先，其次 ``test-targets.json`` 的后端路径。"""
    if args.get("repo"):
        return os.path.normpath(args["repo"])
    try:
        targets = testscope.read_targets(feature_dir)
    except Exception:
        return ""
    backend = targets.get("backend") or {}
    root = backend.get("path")
    if isinstance(root, testscope.STRING_TYPES) and root.strip():
        return os.path.normpath(root.strip())
    return ""


def _print_record(payload):
    status = payload.get("status") or u"未填写"
    emit(sys.stdout, u"状态：%s\n" % status)
    emit(sys.stdout, u"授权：%s / %s\n" % (payload.get("approvedBy") or u"未填写",
                                          payload.get("approvedAt") or u"未填写"))
    emit(sys.stdout, u"原因：%s\n" % (payload.get("reason") or u"未填写"))
    for index, change in enumerate(payload.get("changes") or [], 1):
        if not isinstance(change, dict):
            continue
        emit(sys.stdout, u"  %d. %s\n" % (index, change.get("file")))
        emit(sys.stdout, u"     before=%s\n" % (change.get("beforeSha256") or u"-")[:12])
        emit(sys.stdout, u"     after =%s\n" % (change.get("afterSha256") or u"-")[:12])
        if change.get("restoredSha256"):
            emit(sys.stdout, u"     restored=%s（%s）\n"
                             % ((change.get("restoredSha256") or "")[:12],
                                change.get("restoredFrom") or u"-"))
        if change.get("beforeDiffersFromHead") is True:
            emit(sys.stdout, u"     ✓ 改动前快照含 HEAD 没有的工作区改动（还原不会丢）\n")
        elif change.get("beforeDiffersFromHead") is None:
            emit(sys.stdout, u"     · 判断不了改动前是否与 HEAD 一致（不在 git 里/文件未提交）\n")
    for item in payload.get("failures") or []:
        if isinstance(item, dict):
            emit(sys.stdout, u"  ✗ %s：%s\n" % (item.get("file") or u"-",
                                                item.get("reason") or u"-"))
            if item.get("message"):
                emit(sys.stdout, u"    %s\n" % item["message"])


def main(argv):
    args = parse_args(argv)
    if args.get("errors"):
        for message in args["errors"]:
            emit(sys.stderr, u"[temporary_config] %s\n" % message)
        return 1
    command = args.get("command") or ""
    if command not in COMMANDS:
        emit(sys.stderr, u"[temporary_config] 要给子命令：apply / restore / status\n")
        return 1
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, u"[temporary_config] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, u"[temporary_config] 认不出项目目录"
                         u"（--project-dir / PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, u"[temporary_config] feature 目录不存在：%s\n" % feature_dir)
        return 1
    repo_root = resolve_repo(args, feature_dir)

    if command == "status":
        described = tempconfig.describe(feature_dir, repo_root)
        if not described.get("record"):
            emit(sys.stdout, u"没有 review/temporary-config.json —— 本轮没登记临时配置。\n")
            return 0
        _print_record(described["record"])
        problems = described.get("problems") or []
        if problems:
            emit(sys.stdout, u"\n**%d 处要改**：\n" % len(problems))
            for item in problems:
                emit(sys.stdout, u"  · %s\n" % (item.get("message") or u""))
            return 1
        emit(sys.stdout, u"\n门禁通过。\n")
        return 0

    if command == "apply":
        try:
            payload = tempconfig.apply(
                feature_dir, repo_root, args.get("changes") or [],
                approved_by=args.get("approved_by") or "",
                reason=args.get("reason") or "",
                approved_at=args.get("approved_at") or "",
                backup_root=args.get("backup_dir") or "")
        except ValueError as error:
            emit(sys.stderr, u"[temporary_config] 拒绝执行：%s\n" % error)
            return 1
        _print_record(payload)
        emit(sys.stdout, u"\n记录已落盘：%s\n" % tempconfig.record_path(feature_dir))
        emit(sys.stdout, u"收尾记得还原：python \"<插件根目录>/hooks/temporary_config.py\" "
                         u"restore --feature \"<特性名>\"\n")
        return 0

    reconciled = {}
    for target, path in args.get("reconciled") or []:
        if not target or not path:
            emit(sys.stderr, u"[temporary_config] --reconciled 要写成 "
                             u"<记录里的 file>=<合并后的文件>\n")
            return 1
        reconciled[target] = path
    result = tempconfig.restore(feature_dir, repo_root=repo_root,
                                reconciled=reconciled, only=args.get("only") or [])
    if result.get("status") == "missing":
        for message in result.get("problems") or []:
            if message:
                emit(sys.stdout, u"%s\n" % message)
        return 0
    _print_record(result.get("payload") or {})
    emit(sys.stdout, u"\n还原 %d 个，失败 %d 个。\n"
                     % (result.get("restored") or 0, result.get("failed") or 0))
    for message in result.get("problems") or []:
        if message:
            emit(sys.stderr, u"[temporary_config] %s\n" % message)
    if result.get("status") != tempconfig.RESTORED:
        emit(sys.stderr, u"[temporary_config] 还原没完成 —— 门禁（evidence_check.py）会硬拦，"
                         u"别把放宽留进交付。\n")
        return 1
    emit(sys.stdout, u"临时配置已还原到改动前的快照（不是 HEAD）。\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback
        emit(sys.stderr, u"[temporary_config] 出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(1)
