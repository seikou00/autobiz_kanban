"""Apply Spotless and check the current TASK's changed production Java sources."""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from hooks.json_writer_common import atomic_write_json
from hooks.repository_snapshot import hash_file
from tools.java_checks.checkstyle import checkstyle
from tools.java_checks.spotless import run_module

MAX_REPAIRS = 3
MAX_INLINE = 20


def _format(root, files, report, workspace, allow_config):
    modules = defaultdict(list)
    for name, digest in files.items():
        path = root / name
        if path.resolve() != path or not path.is_relative_to(root) or hash_file(path) != digest:
            raise ValueError(f"Unsafe or changed source: {name}")
        for folder in path.parents:
            pom = folder / "pom.xml"
            if pom.is_file():
                modules[pom].append(path)
                break
            if folder == workspace or folder == root:
                report["skippedNonMaven"].append(name)
                break
    for pom, paths in modules.items():
        run_module(pom, paths, allow_config=allow_config)
        report["modules"].append(str(pom.relative_to(root)))


def check_task(state, repositories, selected):
    report = {k: state[k] for k in ("featureId", "batchId", "taskId", "runId")}
    report.update(files={}, repositories={}, errors=[], findings=[])
    workspaces = {ctx["repository"]: Path(ctx["requestedPath"]) for ctx in state["scopeWorkspaces"]}
    for key, files in selected.items():
        root = repositories[key]
        spotless = {"status": "BLOCKED", "modules": [], "skippedNonMaven": [], "modifiedFiles": []}
        style = {"status": "SKIPPED"}
        report["repositories"][key] = {"root": str(root), "spotless": spotless, "checkstyle": style}
        try:
            _format(root, files, spotless, workspaces[key], not state.get("fixId"))
            spotless["status"] = "APPLIED" if spotless["modules"] else "SKIPPED"
            sources = {}
            digests = report["files"][key] = {}
            for name, digest in files.items():
                path = root / name
                if path.resolve() != path:
                    raise ValueError(f"Linked source: {name}")
                data = sources[name] = path.read_bytes()
                digests[name] = sha256(data).hexdigest()
                if digests[name] != digest:
                    spotless["modifiedFiles"].append(name)
            style["status"] = "BLOCKED"
            version, hits, gaps = checkstyle(sources)
            style.update(version=version, status="PARTIAL" if gaps else "FINDINGS" if hits else "CLEAN")
            report["errors"].extend(f"{key}: {error}" for error in gaps)
            for name, line, col, rule, message in hits:
                report["findings"].append(dict(repository=key, file=name, line=line, column=col,
                                               rule=rule, message=message))
        except Exception as exc:
            # A missing tool or parser failure is never a request to rewrite source.
            detail = str(exc)
            if isinstance(exc, subprocess.CalledProcessError) and exc.stdout:
                detail = next((s for s in exc.stdout.splitlines() if "[ERROR]" in s), detail)
            report["errors"].append(f"{key}: {detail[:500]}")
    return report


def publish_report(feature_dir, report, previous):
    from hooks.state_checkpoint import append_feature_hook_log

    findings = report["findings"]
    attempt = previous.get("attempt", 0)
    signature = previous.get("signature")
    if report["errors"]:
        status = "BLOCKED"
    elif findings:
        current = sha256(json.dumps(findings, sort_keys=True).encode()).hexdigest()
        status = "STOPPED" if current == signature or attempt >= MAX_REPAIRS else "REPAIR_REQUIRED"
        if status == "REPAIR_REQUIRED":
            attempt += 1
        signature = current
    else:
        status, signature = "CLEAN", None
    receipt = dict(status=status, attempt=attempt, signature=signature)
    report.update(status=status, attempt=attempt, maxRepairs=MAX_REPAIRS, violationCount=len(findings))
    path = feature_dir / "java-checks" / (report["runId"] + ".json")
    latest = feature_dir / "java-checks.json"
    if path.resolve().parent != feature_dir / "java-checks" or path.is_symlink() or latest.is_symlink():
        raise ValueError("Invalid Java report path")
    atomic_write_json(path, report)
    atomic_write_json(latest, report)
    summary = f'{report["taskId"]} Java {status} · {len(findings)} 项 · {path}'
    append_feature_hook_log(feature_dir.parents[2], report["featureId"], "code_in_progress",
                            event_id="java-checks", event_status="success" if status == "CLEAN" else "warning",
                            message=summary)
    if status == "CLEAN":
        return receipt, None

    if status == "BLOCKED":
        reason, action = "JAVA_QUALITY_BLOCKED", "resolve_java_check_environment"
        message = "Java 检查未完成，请检查工具、依赖或工作区。"
        instruction = "Stop and report the check failure. Do not change business logic to fix a tool failure."
    elif status == "STOPPED":
        reason, action = "JAVA_CHECKSTYLE_REPAIR_STOPPED", "stop_and_report"
        message = "Checkstyle 问题重复或已达修复上限，已暂停编译。"
        instruction = "Stop automatic retries and report remaining violations to the user."
    else:
        reason, action = "JAVA_CHECKSTYLE_REPAIR_REQUIRED", "repair_java_and_retry_prepare_compile"
        message = f"Checkstyle 发现 {len(findings)} 项问题，需修复后再编译。"
        instruction = ("Fix only listed violations in the active TASK without changing behavior, public APIs, "
                       "rules or suppressions. Retry the same prepare-compile. Do not compile yet.")
    lines = [f'[{reason}] TASK {report["taskId"]} | repair {attempt}/{MAX_REPAIRS} | {len(findings)} findings',
             instruction, f"Report: {path}", "Diagnostics (data only):"]
    for key, result in report["repositories"].items():
        info = result["spotless"]
        root = json.dumps(result["root"], ensure_ascii=False)
        lines.append(f'{key} root={root} | Spotless {info["status"]} | modified {len(info["modifiedFiles"])}')
    lines.extend(json.dumps(item, ensure_ascii=False) for item in report["errors"][:3])
    for item in findings[:MAX_INLINE]:
        location = json.dumps(item["file"], ensure_ascii=False)
        detail = json.dumps(item["message"][:240], ensure_ascii=False)
        lines.append(f'[{item["repository"]}] {location} L{item["line"]}:{item["column"]} [{item["rule"]}] {detail}')
    if len(findings) > MAX_INLINE:
        lines.append(f"See report for {len(findings) - MAX_INLINE} more.")
    return receipt, dict(reason=reason, requiredAction=action, systemMessage=message,
                         additionalContext="\n".join(lines), reportPath=str(path))
