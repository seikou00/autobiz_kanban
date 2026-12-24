#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compute the code candidate digest bound to verification decisions."""

from __future__ import print_function

import hashlib
import json
import subprocess
from pathlib import Path

from board_core.review import filters
from hooks.git_runtime import git_command


def _git_bytes(root, args):
    process = subprocess.run(
        git_command("-C", str(root), *args),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if process.returncode != 0:
        raise ValueError(
            "CANDIDATE_DIGEST_UNRESOLVED: git {} failed at {}: {}".format(
                " ".join(args), root, process.stderr.decode("utf-8", errors="replace").strip()
            )
        )
    return process.stdout


def _git_bytes_optional(root, args):
    process = subprocess.run(
        git_command("-C", str(root), *args),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    return process.stdout if process.returncode == 0 else None


def _git_root(path):
    result = _git_bytes_optional(path, ["rev-parse", "--show-toplevel"])
    if result is None:
        return None
    value = result.decode("utf-8", errors="replace").strip()
    return Path(value).resolve() if value else None


def _plan_repositories(workspace, feature):
    plan_path = Path(workspace) / ".autobizdevops" / "features" / feature / "plan.json"
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(
            "CANDIDATE_DIGEST_UNRESOLVED: 无法读取 Plan {}: {}".format(plan_path, exc)
        )
    except ValueError as exc:
        raise ValueError(
            "CANDIDATE_DIGEST_UNRESOLVED: Plan 不是合法 JSON {}: {}".format(plan_path, exc)
        )
    bindings = plan.get("codeWorkspaces") if isinstance(plan, dict) else None
    if not isinstance(bindings, dict) or not bindings:
        raise ValueError(
            "CANDIDATE_DIGEST_UNRESOLVED: Plan 缺少非空 codeWorkspaces: {}".format(plan_path)
        )

    repositories = {}
    for workspace_ref, raw_path in sorted(bindings.items()):
        if not isinstance(workspace_ref, str) or not workspace_ref.strip() or not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError(
                "CANDIDATE_DIGEST_UNRESOLVED: Plan codeWorkspaces 包含无效绑定 {}".format(workspace_ref)
            )
        root = _git_root(Path(raw_path).expanduser().resolve())
        if root is None:
            raise ValueError(
                "CANDIDATE_DIGEST_UNRESOLVED: Plan workspaceRef={} 不是有效 Git 仓库: {}".format(
                    workspace_ref, raw_path
                )
            )
        repositories.setdefault(root, []).append(workspace_ref)
    return [(root, sorted(refs)) for root, refs in sorted(repositories.items(), key=lambda item: str(item[0]))]


def _compute_digest(repositories):
    digest = hashlib.sha256()
    for root, workspace_refs in repositories:
        digest.update("\0".join(workspace_refs).encode("utf-8"))
        digest.update(str(root).encode("utf-8"))
        head = _git_bytes_optional(root, ["rev-parse", "--verify", "HEAD"])
        if head is None:
            digest.update(b"UNBORN\n")
            digest.update(_git_bytes(root, ["diff", "--binary", "--cached", "--", "."]))
            digest.update(_git_bytes(root, ["diff", "--binary", "--", "."]))
        else:
            digest.update(head)
            digest.update(_git_bytes(root, ["diff", "--binary", "HEAD", "--", "."]))
        untracked = _git_bytes(
            root, ["ls-files", "--others", "--exclude-standard", "-z"]
        ).split(b"\0")
        for raw_path in sorted(value for value in untracked if value):
            relative = raw_path.decode("utf-8", errors="surrogateescape")
            # 插件自己的产物（``.autobizdevops/`` / ``.autobiz-ab-*``）不算代码变化。
            if filters.is_plugin_artifact_path(relative):
                continue
            path = root / relative
            digest.update(raw_path)
            if path.is_file():
                digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _cache_path(workspace, feature):
    return (Path(workspace) / ".autobizdevops" / "features" / feature
            / "review" / "evidence" / "candidate-digest-cache.json")


def _stat_token(path):
    try:
        stat = path.stat()
        return ("%d:%d" % (int(stat.st_size), int(stat.st_mtime_ns))).encode("ascii")
    except OSError:
        return b"missing"


def _fingerprint(repositories):
    """Cheap fingerprint that changes whenever the digest inputs change.

    Built from HEAD + ``git status --porcelain -z`` + size/mtime of every
    changed/untracked file.  Avoids hashing whole untracked trees (build
    output, logs, screenshots) on every tool call; any content change moves
    size or mtime, which invalidates the cache and triggers a real digest.
    """
    fingerprint = hashlib.sha256()
    for root, workspace_refs in repositories:
        fingerprint.update("\0".join(workspace_refs).encode("utf-8"))
        fingerprint.update(str(root).encode("utf-8"))
        fingerprint.update(_git_bytes_optional(root, ["rev-parse", "--verify", "HEAD"]) or b"UNBORN")
        status = _git_bytes(root, ["status", "--porcelain", "-z", "--untracked-files=all"])
        tokens = [token for token in status.split(b"\0") if token]
        fingerprint.update(b"\0STATUS\0")
        for token in tokens:
            relative = token[3:] if len(token) >= 4 and token[2:3] == b" " else token
            text = relative.decode("utf-8", errors="surrogateescape")
            # 插件自己的产物（``.autobizdevops/`` / ``.autobiz-ab-*``）不算代码变化。
            if filters.is_plugin_artifact_path(text):
                continue
            fingerprint.update(token)
            fingerprint.update(b"\0")
            fingerprint.update(_stat_token(root / text))
            fingerprint.update(b"\0")
    return fingerprint.hexdigest()


def _read_cache(path):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _write_cache(path, fingerprint, digest):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(json.dumps({
            "schemaVersion": 1,
            "fingerprint": fingerprint,
            "digest": digest,
        }, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
    except OSError:
        pass


def compute(workspace, feature, use_cache=True):
    repositories = _plan_repositories(workspace, feature)
    cache_path = None
    fingerprint = None
    if use_cache:
        try:
            cache_path = _cache_path(workspace, feature)
            fingerprint = _fingerprint(repositories)
            cached = _read_cache(cache_path)
            if cached and cached.get("fingerprint") == fingerprint \
                    and isinstance(cached.get("digest"), str):
                return cached["digest"]
        except ValueError:
            raise
        except Exception:
            cache_path = None
    digest = _compute_digest(repositories)
    if cache_path is not None and fingerprint:
        _write_cache(cache_path, fingerprint, digest)
    return digest
