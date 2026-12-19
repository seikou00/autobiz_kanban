"""Adapt Lite component receipts and standard Code dialogues to a common view."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

from hooks import lite_delivery as lite
from hooks.code_dialogue_ownership import batch_fix_dir, code_dialogue_run_matches, code_dialogue_threads, read_code_dialogues
from hooks.evidence_store import read_records, stream_path
from hooks.parallel_runtime import batch_workspace_ref
from hooks.plan_json import load_plan_bundle, normalize_status, task_set_digest
from hooks.repository_snapshot import capture_file_snapshot
from hooks.review_changes import clean, collect, digest, MAX_ROWS, MAX_TOTAL
from hooks.task_run_integrity import task_run_integrity_error


def _unit(report, key, title, status, refs, checks, **fields):
    report["units"].append(dict(id=key, title=clean(title), status=status, refs=[clean(v) for v in refs],
                                checks=checks, **fields))


def _summary(base, fix_id):
    path = batch_fix_dir(base, fix_id) / "receipt.json"
    receipt = json.loads(lite._safe_path(base, path.relative_to(base)).read_text(encoding="utf-8"))
    if receipt["fixId"] != fix_id:
        raise ValueError("修复回执不匹配")
    return clean(receipt.get("reviewSummary", ""))


def _check_text(item, current):
    command = [Path(item["argv"][0]).name]
    command += [v for v in item["argv"][1:] if v in {
        "compile", "build", "typecheck", "test", "unittest", "pytest", "lint", "tsc", "check", "compileall"
    }]
    if not current:
        result = "已过期"
    elif item.get("inProgress") or "已中断" in item.get("failureReason", ""):
        result = "运行中或中断"
    else:
        result = "通过" if item["exitCode"] == 0 else "失败"
    return f"{clean(' '.join(command))} · {clean(item['subdir'])} · {result}"


def lite_view(base, record, report):
    runtime = lite.read_runtime(base)
    lite._require_approval(base, runtime, record)
    if not runtime.get("baselines"):
        raise ValueError("尚未执行 Lite begin")
    spec = (base / lite.SPEC).read_text(encoding="utf-8")
    sections = {}
    for line in spec.splitlines():
        if line.startswith("## "):
            section = sections.setdefault(line[3:].strip(), [])
        elif line.strip() and sections:
            section.append(clean(line.strip("- ")))
    report["goal"] = clean(" ".join(sections.get("目标", [])))
    report["criteria"] = sections.get("验收标准", [])
    report["basis"] = record["litePlanSha256"]
    report["session"] = digest([record.get("iteration"), runtime["baselines"]])
    history = runtime.get("fixHistory", [])
    revision = history[-1] if history else None
    if runtime.get("summarySha256"):
        # A new edit after summarize invalidates the summary without making
        # the current working differences unavailable to the reviewer.
        try:
            lite.validate_delivery(base, record)
        except lite.LiteError:
            if revision:
                raise
            report["phase"] = "摘要已过期"
            report["warnings"].append("当前源码或验证与交付摘要不一致，请重新核对。")
        else:
            report["summary"] = runtime["summarySha256"]
    if report.get("summary"):
        report["phase"] = "已生成摘要" if record["checkpoint"] == "lite_code_in_progress" else "已交付"
        if revision:
            report["fix"] = revision["fixId"]
            report["review"] = _summary(base, revision["fixId"])
        else:
            body = (base / lite.SUMMARY).read_text(encoding="utf-8")
            report["review"] = clean(body.partition("## 验收与自审")[2].split("\n## ")[0])
    budget = [MAX_ROWS, MAX_TOTAL]
    for repo_id, repo in lite._selected(runtime).items():
        root = lite._bound_root(repo)
        modes = lite._bound_components(repo, root)
        if revision:
            revised = revision["repos"][repo_id]
            head = revised["snapshot"]["head"]
            receipts = revised["verificationReceipts"]
            changed = set(revised["outstandingPaths"]) | set(revised["changedPaths"])
            source = None
        else:
            changes = lite._changes(base, runtime, repo_id, repo)
            head = runtime["baselines"][repo_id]["head"]
            receipts = [r for r in runtime.get("receipts", {}).values() if r["repoId"] == repo_id]
            changed = set(changes)
            source = lite._digest(changes)
        paths = {}
        for component, mode in modes.items():
            key = f"{repo_id}:{component}"
            checks = [_check_text(r, revision is not None or r["changeSha256"] == source)
                      for r in receipts if runtime["version"] == 1 or r["scopePath"] == component]
            _unit(report, key, component, "仅验证" if mode == "verify" else "实现",
                  ["LITE_SPEC.md · 验收标准"], checks or ["待验证"], repo=repo_id, head=head,
                  evidence=source or revision["fixId"])
            if mode == "edit":
                for name in changed:
                    if lite._under_component(root, Path(name), Path(component)):
                        paths[name] = [key]
        rows = collect(root, repo_id, head, paths, budget)
        if revision:
            for row in rows:
                row["fixChange"] = row["path"] in revised["changedPaths"]
            if lite._snapshot(root, base, version=runtime["version"]) != revised["snapshot"]:
                raise ValueError("生成修复检视时源码发生变化")
        elif paths and lite._digest(lite._changes(base, runtime, repo_id, repo)) != source:
            raise ValueError("生成检视时源码发生变化")
        report["files"].extend(rows)


def _checks(run, evidence, records):
    if evidence.get("productionCompileSkipped") is True:
        return ["按策略跳过编译 · " + clean(evidence.get("productionCompilePolicy", {}).get("stack", ""))]
    if run.get("frontendVerificationPath"):
        return ["前端回检已登记"]
    proof = records.get(evidence.get("productionCompileEvidenceId"), {})
    result = proof.get("compile", {})
    if (proof.get("action") == "production_compile" and proof.get("taskId") == run["taskId"]
            and run["runId"] in (proof.get("runId"), proof.get("taskRunId"))
            and result.get("exitCode") == result.get("logExitCode") == 0):
        return ["生产编译通过 · " + proof["evidenceId"]]
    return ["无匹配的验证证据"]


def _task_runs(base, task_id, batch_id, ledger, entry):
    folder = lite._safe_path(base, Path(".task-runs") / task_id)
    for path in folder.glob("*.json"):
        run = json.loads(lite._safe_path(folder, path.name).read_text(encoding="utf-8"))
        if not (code_dialogue_run_matches(run, ledger["id"], batch_id, code_dialogue_threads(entry))
                or (run.get("fixId") and run["fixId"] in entry.get("fixHistory", []))):
            continue
        if run.get("taskId") != task_id or run.get("runId") != path.stem or task_run_integrity_error(run):
            raise ValueError("任务版本不匹配")
        yield run


def standard_view(base, record, report, heads):
    plan = load_plan_bundle(base)
    ledger = read_code_dialogues(base)
    if not ledger or ledger.get("digest") != task_set_digest(plan.root, plan.batches):
        raise ValueError("当前批次与计划不匹配")
    report.update(session=ledger["id"], basis=ledger["digest"])
    records = {row["evidenceId"]: row for row in read_records(stream_path(base))}
    order = {key: idx for idx, key in enumerate(records)}
    repos = {}
    delivered = True
    for batch in plan.root["batches"]:
        bid = batch["id"]
        entry = ledger["batches"].get(bid)
        if not entry:
            delivered = False
            continue
        repo = batch_workspace_ref(plan.batches[bid])
        checkout = Path(plan.root["codeWorkspaces"][repo])
        if not checkout.is_absolute():
            raise ValueError("仓库绑定已变化")
        root = lite._git_root(checkout)
        info = repos.setdefault(root, dict(repo=repo, paths={}, expected={}, order={}, baseline=None))
        done = bool(entry.get("receiptId") and batch.get("deliveryReceiptId") == entry["receiptId"]
                    and batch.get("deliveryRunId") == ledger["id"] and normalize_status(batch.get("status")) == "done")
        delivered &= done
        phase = "已交付" if done else "回执已写，待交付" if entry.get("receiptId") else "待批次复核"
        summary = clean(entry.get("reviewSummary", ""))
        if entry.get("fixHistory"):
            fix = entry["fixHistory"][-1]
            summary = _summary(base, fix)
            report["fix"] = fix
        for task in plan.batches[bid]["tasks"]:
            tid = task["id"]
            runs = sorted(_task_runs(base, tid, bid, ledger, entry), key=lambda r: (r["startedAt"], r["runId"]))
            eid = task.get("latestImplementationEvidenceId")
            active = next((r for r in reversed(runs) if r["status"] in
                           {"started", "in_progress", "implementation_recording"}), None)
            run = active or next((r for r in runs if eid and r.get("implementationEvidenceId") == eid), None)
            refs = [*task.get("specRefs", []), *task.get("designRefs", []), *task.get("decisionIds", [])]
            details = dict(repo=repo, batch=bid, dependsOn=task.get("dependsOn", []),
                           review=summary, receipt=entry.get("receiptId", ""),
                           fix=entry["fixHistory"][-1] if entry.get("fixHistory") else "",
                           tests=[clean(v) for v in task.get("testPoints", [])])
            title = task.get("goal") or task.get("title") or tid
            if not run:
                _unit(report, tid, title, "证据不可用" if eid else "计划", refs, ["待验证"], **details)
                continue
            if Path(run["codeWorkspace"]).resolve() != root.resolve():
                raise ValueError("任务仓库与计划不符")
            first = min(runs, key=lambda r: (r["startedAt"], order.get(r.get("implementationEvidenceId"), len(records))))
            if info["baseline"] is None or first["runId"] == heads[info["repo"]]["run"]:
                info["baseline"] = first["snapshot"]
                if info["repo"] not in heads:
                    try:
                        head = lite._git(root, "rev-parse", "--verify", "HEAD").decode().strip()
                    except subprocess.CalledProcessError:
                        head = ""
                    heads[info["repo"]] = {"head": head, "run": first["runId"]}
            details.update(run=run["runId"], head=heads[info["repo"]]["head"])
            if active:
                after = capture_file_snapshot(root, exclude_feature_artifacts=True)
                paths = {p for p in run["snapshot"].keys() | after.keys() if run["snapshot"].get(p) != after.get(p)}
                paths.update(records.get(eid, {}).get("changedFiles", []))
                status, checks, rank = "进行中", ["待验证"], len(records)
            else:
                ev = records.get(eid, {})
                if (ev.get("taskId") != tid or ev.get("action") != "implementation"
                        or run["runId"] not in (ev.get("taskRunId"), ev.get("runId"))
                        or (done and entry["implementationEvidenceIds"].get(tid) != eid)):
                    raise ValueError("任务实现证据已失效")
                after, paths, rank = run["finalSnapshot"], ev["changedFiles"], order[eid]
                details.update(evidence=eid, supporting=ev.get("supportingFiles", []))
                status, checks = phase, _checks(run, ev, records)
                if ev.get("completionMode") == "verified_existing":
                    status += " · 复用已有实现"
            _unit(report, tid, title, status, refs, checks, **details)
            for name in paths:
                info["paths"].setdefault(name, []).append(tid)
                if rank >= info["order"].get(name, -1):
                    info["expected"][name] = after.get(name)
                    info["order"][name] = rank
    if delivered:
        report["phase"] = "批次已登记，待完成门禁" if record["checkpoint"] == "code_in_progress" else "已交付"
    budget = [MAX_ROWS, MAX_TOTAL]
    for root, info in repos.items():
        repo = info["repo"]
        rows = collect(root, repo, heads.get(repo, {}).get("head"), info["paths"], budget,
                       before=info["baseline"], expected=info["expected"])
        report["files"].extend(rows)
    stale = {tid for row in report["files"] if row.get("stale") for tid in row["units"]}
    if stale:
        report["phase"] = "源码已变化"
        for unit in report["units"]:
            if unit["id"] in stale:
                unit.update(checks=["已过期，请重新核实"], status="证据与源码不一致")
