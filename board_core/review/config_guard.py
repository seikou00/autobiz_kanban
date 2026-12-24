# -*- coding: utf-8 -*-
"""临时配置变更的收口核对：授权、状态与还原后内容哈希。

**只读，不还原** —— 还原走 ``hooks/temporary_config.py restore``（基准是改动前的
工作区快照，不是 ``HEAD``）。这里逐文件重算 SHA256：

- 新格式按 ``restoredSha256`` 核对，且要求 ``restoredSha256 != afterSha256``
  —— 只写个字段、临时改动还在文件里，不算还原；
- 旧格式没有 ``restoredSha256`` 时仍按 ``beforeSha256`` 核对，兼容存量记录，
  但会提示「没记录快照来源」，因为旧流程里那句 ``git checkout HEAD --`` 正是
  把工作区未提交改动（白名单）一起覆盖掉的元凶。
"""

import hashlib
import os
import re

from . import evidence
from .safewrite import to_text

NAME = "temporary-config.json"
_SHA = re.compile(r"^[0-9a-f]{64}$")
_RESTORE_HINT = (u'运行 python "<插件根目录>/hooks/temporary_config.py" '
                 u'restore --feature "<特性名>"')


def _problem(message):
    return {"area": u"临时配置", "level": "error", "message": to_text(message)}


def _note(message):
    return {"area": u"临时配置", "level": "note", "message": to_text(message)}


def _sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(64 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def check(feature_dir, repo_root=""):
    """返回问题/提示列表；文件不存在表示本轮没有临时配置变更。"""
    path = os.path.join(feature_dir or "", "review", NAME)
    result = evidence.read_json(path)
    if result.get("status") == "missing":
        return []
    if result.get("status") != "ok" or not isinstance(result.get("payload"), dict):
        return [_problem(u"%s 存在但无法解析：%s" % (NAME, result.get("reason") or "原因未知"))]
    payload = result["payload"]
    problems = []
    notes = []
    if payload.get("authorized") is not True:
        problems.append(_problem(u"临时配置没有用户明确授权（authorized=true）"))
    approved = to_text(payload.get("approvedBy") or "").strip().lower()
    if not approved or approved in ("agent", "plugin", "autobiz", "autobizdevops"):
        problems.append(_problem(u"approvedBy 必须是真实用户，不能由 agent/plugin 自批"))
    if not to_text(payload.get("approvedAt") or "").strip():
        problems.append(_problem(u"缺少 approvedAt"))
    if not to_text(payload.get("reason") or "").strip():
        problems.append(_problem(u"缺少临时变更原因"))
    status = to_text(payload.get("status") or "").strip().lower()
    if status != "restored":
        problems.append(_problem(u"临时配置状态为 %s，收口前必须还原并标为 restored"
                                 u"（%s）" % (status or "未填写", _RESTORE_HINT)))
    changes = payload.get("changes")
    if not isinstance(changes, list) or not changes:
        problems.append(_problem(u"changes 必须是非空列表"))
        return problems + notes
    for index, change in enumerate(changes, 1):
        if not isinstance(change, dict):
            problems.append(_problem(u"changes[%d] 不是对象" % index))
            continue
        raw = to_text(change.get("file") or "").strip()
        before = to_text(change.get("beforeSha256") or "").strip().lower()
        after = to_text(change.get("afterSha256") or "").strip().lower()
        restored = to_text(change.get("restoredSha256") or "").strip().lower()
        if not raw:
            problems.append(_problem(u"changes[%d] 缺少 file" % index))
            continue
        if not _SHA.match(before):
            problems.append(_problem(u"changes[%d] 的 beforeSha256 不是 sha256" % index))
            continue
        if after and not _SHA.match(after):
            problems.append(_problem(u"changes[%d] 的 afterSha256 不是 sha256" % index))
            continue
        if restored and not _SHA.match(restored):
            problems.append(_problem(u"changes[%d] 的 restoredSha256 不是 sha256" % index))
            continue
        if after and after == before:
            problems.append(_problem(
                u"changes[%d] 的 afterSha256 与 beforeSha256 相同 —— 临时改动前后一致，"
                u"这条记录无效：%s" % (index, raw)))
            continue
        if restored and after and restored == after:
            problems.append(_problem(
                u"changes[%d] 的 restoredSha256 与 afterSha256 相同 —— 临时改动还在文件里，"
                u"不算还原：%s（%s）" % (index, raw, _RESTORE_HINT)))
            continue
        target = raw if os.path.isabs(raw) else os.path.join(repo_root or "", raw)
        target = os.path.realpath(target)
        if repo_root and not os.path.isabs(raw):
            root = os.path.normcase(os.path.realpath(repo_root))
            try:
                inside = os.path.commonpath([root, os.path.normcase(target)]) == root
            except ValueError:
                inside = False
            if not inside:
                problems.append(_problem(u"changes[%d] 的文件路径越出仓库：%s" % (index, raw)))
                continue
        if not os.path.isfile(target):
            problems.append(_problem(u"changes[%d] 的还原文件不存在：%s" % (index, raw)))
            continue
        try:
            current = _sha(target)
        except OSError as error:
            problems.append(_problem(u"changes[%d] 无法读取还原文件：%s" % (index, error)))
            continue
        expected = restored or before
        label = u"restoredSha256" if restored else u"beforeSha256"
        if current != expected:
            problems.append(_problem(
                u"changes[%d] 尚未还原到 %s：%s（当前 %s，期望 %s；%s）"
                % (index, label, raw, current[:12], expected[:12], _RESTORE_HINT)))
            continue
        # **快照来源**：旧格式没这一项，无法证明改动前取的是工作区而不是 HEAD。
        if "beforeDiffersFromHead" not in change:
            notes.append(_note(
                u"changes[%d] 没记录改动前快照是否来自工作区：旧流程可能用 "
                u"``git checkout HEAD --`` 还原过，工作区里未提交的改动（如白名单）"
                u"会被一起覆盖。建议用 hooks/temporary_config.py 重新登记：%s"
                % (index, raw)))
        elif change.get("beforeDiffersFromHead") is True:
            notes.append(_note(
                u"changes[%d] 的改动前快照含 HEAD 没有的工作区改动（如白名单），"
                u"还原按这份快照写回，不会丢：%s" % (index, raw)))
        elif (to_text(change.get("beforeSource") or "").strip() == "backup"
              and change.get("beforeDiffersFromHead") is False):
            notes.append(_note(
                u"changes[%d] 的改动前快照来自手工备份且与 HEAD 一致：若改动前工作区"
                u"还有未提交改动（如白名单），备份里没有它们，还原会丢 —— 核对一下 "
                u"%s" % (index, change.get("beforeBackup") or raw)))
    return problems + notes
