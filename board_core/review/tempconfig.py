# -*- coding: utf-8 -*-
"""**临时配置的受控改写与还原** —— 基准永远是「改动前的工作区文件」，不是 ``HEAD``。

**为什么要有它**：以前临时改认证/签名配置靠 agent 手工 ``edit`` + ``git checkout
HEAD -- <文件>`` 还原，``beforeSha256`` 又常被写成 ``HEAD`` 版本的哈希。结果是
工作区里还没提交的改动（例如刚加进白名单的那一行）在还原时被整文件覆盖，服务
随后一直 401 —— 排查时看到的现象就是「我加的白名单被还原了」。

这里把 apply / restore 收成一条命令：

- ``apply``    —— 先给**当前工作区**文件做快照（备份放仓库外），再写入临时内容；
- ``register`` —— 文件已经被改过了，补登记：必须给出改动前的备份，
  不允许拿 ``HEAD`` 版本充当「改动前」；
- ``restore``  —— 只在文件仍是「改完的样子」时才写回快照；文件在临时改动之后
  又被用户改过，就**拒绝覆盖**并报 ``user-modified-after-temporary-change``，
  交给人工合并（合并结果用 ``--reconciled`` 交回）。

还原结果写进 ``review/temporary-config.json`` 的 ``restoredSha256``，由
``config_guard`` 逐文件重算 SHA256 校验。凭据值不落记录，只记哈希与备份路径。
"""

import hashlib
import os
import subprocess
import tempfile
import time

from . import evidence
from . import safewrite
from .safewrite import to_text

NAME = "temporary-config.json"
BACKUP_DIRNAME = "temporary-config-backup"

ACTIVE = "active"
RESTORED = "restored"
FAILED = "restore_failed"

_REJECTED_APPROVERS = ("agent", "plugin", "autobiz", "autobizdevops")


def record_path(feature_dir):
    """``review/temporary-config.json`` 的绝对路径。"""
    return os.path.join(feature_dir or "", "review", NAME)


def read_record(feature_dir):
    """读记录；不存在或解析不了就返回空 dict（由门禁去报具体问题）。"""
    result = evidence.read_json(record_path(feature_dir))
    payload = result.get("payload") if result.get("status") == "ok" else None
    return payload if isinstance(payload, dict) else {}


def _sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    """文件 SHA256；读不了返回空串。"""
    try:
        with open(path, "rb") as handle:
            digest = hashlib.sha256()
            while True:
                chunk = handle.read(64 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()
    except (OSError, IOError):
        return ""


def _read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def _write_bytes(path, data):
    """原子写二进制（临时文件 + ``os.replace``，失败不留半个文件）。"""
    safewrite.ensure_parent(path)
    temporary = "%s.tmp-%d-%d" % (path, os.getpid(), int(time.time() * 1000) % 100000)
    handle = open(temporary, "wb")
    try:
        handle.write(data)
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except Exception:
            pass
    finally:
        handle.close()
    try:
        os.replace(temporary, path)
    except Exception:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass
        raise
    return path


def _inside(root, path):
    try:
        root_norm = os.path.normcase(os.path.realpath(root))
        path_norm = os.path.normcase(os.path.realpath(path))
        return os.path.commonpath([root_norm, path_norm]) == root_norm
    except ValueError:
        return False


def repo_relative(repo_root, path):
    """仓库内 → POSIX 相对路径；仓库外 → 绝对路径。"""
    absolute = os.path.realpath(path)
    if not repo_root or not _inside(repo_root, absolute):
        return absolute
    return os.path.relpath(absolute, os.path.realpath(repo_root)).replace(os.sep, "/")


def resolve_target(repo_root, raw):
    """记录里的 ``file`` → 绝对路径。"""
    raw = to_text(raw).strip()
    if not raw:
        return ""
    if os.path.isabs(raw):
        return os.path.realpath(raw)
    return os.path.realpath(os.path.join(repo_root or "", raw))


def backup_dir(feature_dir, repo_root="", override=""):
    """备份目录 —— 显式给了就用；默认放在 feature 里，**落在仓库内就换到系统临时目录**。"""
    if override:
        return os.path.abspath(override)
    candidate = os.path.join(feature_dir or "", "review", BACKUP_DIRNAME)
    if repo_root and _inside(repo_root, candidate):
        candidate = os.path.join(
            tempfile.gettempdir(), "autobizdevops-temporary-config",
            os.path.basename(os.path.normpath(os.path.realpath(feature_dir or ""))) or "feature")
    return candidate


def head_bytes(repo_root, target):
    """``HEAD`` 里这个文件的内容；拿不到（不在仓库/没提交/git 不可用）返回 ``None``。"""
    if not repo_root or not os.path.isdir(repo_root):
        return None
    relative = repo_relative(repo_root, target)
    if os.path.isabs(relative):
        return None
    try:
        process = subprocess.Popen(
            ["git", "-C", repo_root, "show", "HEAD:%s" % relative.replace(os.sep, "/")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        output, _error = process.communicate()
    except Exception:
        return None
    if process.returncode != 0:
        return None
    return output


def _normalized(data):
    """只把行尾差异抹平 —— CRLF 换行的工作区文件不该被算成「与 HEAD 不同」。"""
    return data.replace(b"\r\n", b"\n")


def differs_from_head(repo_root, target, snapshot):
    """改动前快照与 ``HEAD`` 是否不同；判断不了返回 ``None``。

    ``True`` 是有价值的证据：说明快照保留了**工作区里未提交的改动**（比如白名单），
    还原时不会把它们一起还原掉。
    """
    head = head_bytes(repo_root, target)
    if head is None:
        return None
    return _normalized(head) != _normalized(snapshot)


def apply(feature_dir, repo_root, entries, approved_by, reason,
          approved_at="", backup_root=""):
    """写入临时配置并留快照 → 返回记录 payload。

    ``entries`` 每项：

    - ``file``            —— 目标文件（仓库相对或绝对路径，必填）；
    - ``newContent`` / ``newContentFile`` —— 临时写入的内容；
    - ``beforeFile``      —— 改动前的备份（补登记时必填）；
    - ``beforeSha256``    —— 可选，给了就拿它校验备份/快照。

    两个都``没给 newContent`` 也没给 ``newContentFile`` 时按「补登记」处理：
    文件已经是改后的样子，只把 ``beforeFile`` 记为改动前。
    """
    approved_by = to_text(approved_by).strip()
    reason = to_text(reason).strip()
    if not approved_by or approved_by.lower() in _REJECTED_APPROVERS:
        raise ValueError(u"approvedBy 必须是真实用户，不能由 agent/plugin 自批")
    if not reason:
        raise ValueError(u"缺少临时变更原因（--reason）")
    if not entries:
        raise ValueError(u"没有给 --file")

    payload = read_record(feature_dir)
    status = to_text(payload.get("status") or "").strip().lower()
    if status == FAILED:
        raise ValueError(u"上一轮还原失败（restore_failed）还没处理：先跑 restore，"
                         u"或按 review/temporary-config.json 里的 failures 人工核对")
    changes = payload.get("changes") if status == ACTIVE else []
    changes = list(changes) if isinstance(changes, list) else []
    taken = set(to_text(item.get("file")).strip() for item in changes
                if isinstance(item, dict))
    folder = backup_dir(feature_dir, repo_root, backup_root)
    if not os.path.isdir(folder):
        os.makedirs(folder)

    now = approved_at or time.strftime("%Y-%m-%dT%H:%M:%S")
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(u"--file 参数解析失败")
        raw = to_text(entry.get("file")).strip()
        if not raw:
            raise ValueError(u"--file 不能为空")
        target = resolve_target(repo_root, raw)
        if not os.path.isfile(target):
            raise ValueError(u"要改的文件不存在：%s" % raw)
        recorded = repo_relative(repo_root, target)
        if recorded in taken:
            raise ValueError(u"这个文件已经有一条未还原的临时变更：%s" % recorded)

        before_file = to_text(entry.get("beforeFile") or "").strip()
        before_sha = to_text(entry.get("beforeSha256") or "").strip().lower()
        new_file = to_text(entry.get("newContentFile") or "").strip()
        new_text = entry.get("newContent")
        staging = new_file or new_text is not None
        if not staging and not before_file:
            raise ValueError(
                u"%s 既没给新内容、也没给改动前的备份："
                u"apply 用 --new-content-file，补登记用 --before-file" % raw)

        if before_file:
            backup_source = os.path.abspath(before_file)
            if not os.path.isfile(backup_source):
                raise ValueError(u"改动前的备份不存在：%s" % before_file)
            snapshot = _read_bytes(backup_source)
            snapshot_sha = _sha_bytes(snapshot)
            if before_sha and before_sha != snapshot_sha:
                raise ValueError(u"%s 的 --before-sha256 与备份文件对不上（备份是 %s）"
                                 % (raw, snapshot_sha))
        else:
            # 快照 = **当前工作区文件**（不是 HEAD），这是整个修复的关键。
            snapshot = _read_bytes(target)
            snapshot_sha = _sha_bytes(snapshot)
            if before_sha and before_sha != snapshot_sha:
                raise ValueError(u"%s 的 --before-sha256 与当前工作区文件对不上（当前是 %s）"
                                 % (raw, snapshot_sha))

        if new_file:
            if not os.path.isfile(new_file):
                raise ValueError(u"新内容文件不存在：%s" % new_file)
            content = _read_bytes(os.path.abspath(new_file))
        elif new_text is not None:
            content = to_text(new_text).encode("utf-8")
        else:
            content = _read_bytes(target)

        after_sha = _sha_bytes(content)
        if after_sha == snapshot_sha:
            raise ValueError(u"%s 的新内容与改动前一致，等于没有临时变更" % raw)

        if staging:
            _write_bytes(target, content)

        backup_path = os.path.join(
            folder, "%03d-%s" % (len(changes) + 1, os.path.basename(target) or "config"))
        _write_bytes(backup_path, snapshot)

        changes.append({
            "file": recorded,
            "beforeSha256": snapshot_sha,
            "afterSha256": after_sha,
            "beforeBackup": backup_path,
            # 快照是谁给的：worktree = apply 当场取的工作区；backup = 手工补的备份。
            "beforeSource": "backup" if before_file else "worktree",
            # True = 快照里有 HEAD 没有的工作区改动（白名单之类），还原不会丢。
            "beforeDiffersFromHead": differs_from_head(repo_root, target, snapshot),
            "registeredAt": now,
        })
        taken.add(recorded)

    payload = {
        "authorized": True,
        "approvedBy": approved_by,
        # 同一轮里追加变更沿用原授权时间；新一轮（上一轮已还原）重新记。
        "approvedAt": ((to_text(payload.get("approvedAt") or "").strip()
                        if status == ACTIVE else "") or now),
        "reason": reason,
        "status": ACTIVE,
        "changes": changes,
    }
    safewrite.atomic_write_json(record_path(feature_dir), payload)
    return payload


def _failure(raw, reason, message):
    return {"file": raw, "reason": reason, "message": to_text(message)}


def restore(feature_dir, repo_root="", reconciled=None, only=None):
    """按改动前快照还原 → ``{"status", "payload", "restored", "failed", "problems"}``。

    - 文件还是改后的样子 → 写回快照；
    - 文件已经是改动前的样子 → 只补 ``restoredSha256``；
    - 文件在临时改动之后又被改过 → **不覆盖**，记 ``user-modified-after-temporary-change``，
      要给 ``--reconciled``（人工合并后的内容）才继续。

    ``reconciled``：``{记录里的 file 或绝对路径: 合并后的内容文件}``。
    """
    payload = read_record(feature_dir)
    if not payload:
        return {"status": "missing", "payload": {},
                "restored": 0, "failed": 0,
                "problems": [u"没有 review/temporary-config.json —— 本轮没登记过临时配置，不需要还原"]}
    changes = payload.get("changes")
    if not isinstance(changes, list) or not changes:
        return {"status": "missing", "payload": payload,
                "restored": 0, "failed": 0,
                "problems": [u"temporary-config.json 里 changes 为空，没有可还原的内容"]}

    reconciled = dict(reconciled or {})
    wanted = set(to_text(item).strip() for item in (only or []) if to_text(item).strip())
    failures = []
    restored_count = 0

    for index, change in enumerate(changes, 1):
        if not isinstance(change, dict):
            failures.append(_failure(u"changes[%d]" % index, "invalid-change",
                                     u"changes[%d] 不是对象" % index))
            continue
        raw = to_text(change.get("file") or "").strip()
        if wanted and raw not in wanted:
            continue
        before = to_text(change.get("beforeSha256") or "").strip().lower()
        after = to_text(change.get("afterSha256") or "").strip().lower()
        restored_sha = to_text(change.get("restoredSha256") or "").strip().lower()
        target = resolve_target(repo_root, raw)
        if not os.path.isfile(target):
            failures.append(_failure(raw, "file-missing",
                                     u"%s 不存在了，没法核对是否已还原" % raw))
            continue

        current = sha256_file(target)
        if restored_sha and current == restored_sha:
            restored_count += 1
            continue
        if before and current == before:
            change["restoredSha256"] = before
            change["restoredFrom"] = change.get("restoredFrom") or "already-restored"
            restored_count += 1
            continue

        given = ""
        for key in (raw, target, os.path.abspath(target), os.path.realpath(target)):
            if key and key in reconciled:
                given = reconciled[key]
                break

        if after and current == after:
            if given:
                content = _read_bytes(os.path.abspath(given))
                merged_sha = _sha_bytes(content)
                if merged_sha == after:
                    failures.append(_failure(
                        raw, "reconciled-keeps-temporary-change",
                        u"%s 的 --reconciled 内容与临时改动完全一致，等于没还原" % raw))
                    continue
                _write_bytes(target, content)
                change["restoredSha256"] = merged_sha
                change["restoredFrom"] = "reconciled"
                restored_count += 1
                continue
            snapshot_file = to_text(change.get("beforeBackup") or "").strip()
            if not snapshot_file or not os.path.isfile(snapshot_file):
                failures.append(_failure(
                    raw, "backup-missing",
                    u"%s 的改动前备份不在了（%s），不能按快照还原"
                    % (raw, snapshot_file or "记录里没有 beforeBackup")))
                continue
            snapshot = _read_bytes(snapshot_file)
            if before and _sha_bytes(snapshot) != before:
                failures.append(_failure(
                    raw, "backup-hash-mismatch",
                    u"%s 的改动前备份与 beforeSha256 对不上，拒绝用它覆盖" % raw))
                continue
            _write_bytes(target, snapshot)
            change["restoredSha256"] = before or _sha_bytes(snapshot)
            change["restoredFrom"] = "backup"
            restored_count += 1
            continue

        # 既不是改后的样子、也不是改动前的样子 —— 用户在临时改动之后又改过了。
        if given:
            content = _read_bytes(os.path.abspath(given))
            merged_sha = _sha_bytes(content)
            if after and merged_sha == after:
                failures.append(_failure(
                    raw, "reconciled-keeps-temporary-change",
                    u"%s 的 --reconciled 内容与临时改动完全一致，等于没还原" % raw))
                continue
            _write_bytes(target, content)
            change["restoredSha256"] = merged_sha
            change["restoredFrom"] = "reconciled"
            restored_count += 1
            continue

        failures.append(_failure(
            raw, "user-modified-after-temporary-change",
            (u"%s 在临时改动之后又被改过（当前 %s，改后快照 %s）—— 拒绝覆盖。"
             u"先把用户改动与改动前备份合并，再用 --reconciled 交回")
            % (raw, current[:12] or "读不出", (after or "未记录")[:12])))

    # 只有**每条** change 都确认还原过才把记录标成 restored —— ``--only`` 只还原
    # 一部分时状态仍留 active，门禁照样会拦，不会假装整轮都干净了。
    all_restored = True
    for change in changes:
        if not isinstance(change, dict) or not to_text(
                change.get("restoredSha256") or "").strip():
            all_restored = False
            break
    if failures:
        status = FAILED
    elif all_restored:
        status = RESTORED
    else:
        status = ACTIVE
    payload["status"] = status
    payload["restoredAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    if failures:
        payload["failures"] = failures
    else:
        payload.pop("failures", None)
    safewrite.atomic_write_json(record_path(feature_dir), payload)
    problems = [item.get("message") or u"" for item in failures]
    if wanted and not restored_count and not failures:
        problems.append(u"--only 没有匹配到任何未还原的 change：%s"
                        % u"、".join(sorted(wanted)))
    return {
        "status": status,
        "payload": payload,
        "restored": restored_count,
        "failed": len(failures),
        "problems": problems,
    }


def describe(feature_dir, repo_root=""):
    """记录 + 门禁判定，给 ``status`` 子命令用。"""
    from . import config_guard
    return {
        "record": read_record(feature_dir),
        "problems": config_guard.check(feature_dir, repo_root),
    }
