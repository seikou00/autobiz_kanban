"""Record a per-feature Java baseline and run advisory checks after code_done."""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile

from hooks.git_runtime import git_command
from hooks.plan_json import load_plan, plan_json_path
from hooks.repository_snapshot import resolve_git_root
from hooks.paths import get_feature_active_dir
from hooks.state_checkpoint import append_feature_hook_log, safe_feature_slug
from tools.java_checks.checkstyle import checkstyle
from tools.java_checks.spotless import run_module


def git(directory, *args):
    return subprocess.check_output(git_command(*args), cwd=directory, timeout=30, stderr=subprocess.PIPE)


def repositories(directory):
    # TASK Runner binds each batch to a checkout, which can be a nested module.
    bindings = load_plan(plan_json_path(directory)).get("codeWorkspaces")
    if not isinstance(bindings, dict) or not bindings:
        raise ValueError("Missing codeWorkspaces in plan.json")
    roots = defaultdict(set)
    errors = []
    for ref, value in bindings.items():
        try:
            if not isinstance(value, str) or not Path(value).expanduser().is_absolute():
                raise ValueError("Expected an absolute code workspace path")
            path = Path(value).expanduser().resolve(strict=True)
            root = resolve_git_root(path)
            roots[root].add(path.relative_to(root))
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            errors.append(f"{ref}: {exc}")
    return roots, errors


def sources(root, modules, base, previous):
    # Compare against the Code entry commit, not just HEAD's last parent.
    # Recheck files dirty at entry even if they subsequently reverted to HEAD.
    changed = git(root, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff",
                  base, "--", ":(icase)*.java")
    untracked = git(root, "ls-files", "-z", "--others", "--exclude-standard", "--", ":(icase)*.java")
    paths = {os.fsdecode(p) for p in (changed + untracked).split(b"\0") if p}
    result = {}
    for name in sorted(paths.union(previous)):
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() != ".java":
            raise ValueError(f"Invalid source path: {name}")
        if not any(relative.is_relative_to(folder) for folder in modules):
            continue
        path = root / relative
        if not path.is_file():
            continue
        if path.resolve() != path:
            raise ValueError(f"Symlink in source path: {name}")
        digest = sha256(path.read_bytes()).hexdigest()
        if digest != previous.get(name):
            result[name] = digest
    return result


def scan(root, files):
    if not files:
        return {"checkstyle": {"status": "SKIPPED"}, "spotless": {"status": "SKIPPED"}}
    try:
        version, hits, gaps = checkstyle({name: root / name for name in files})
        style = {"status": "PARTIAL" if gaps else "FINDINGS" if hits else "CLEAN",
                 "version": version, "errors": gaps,
                 "findings": [dict(file=f, line=line, column=col, rule=rule, message=msg)
                              for f, line, col, rule, msg in hits]}
    except Exception as exc:
        style = {"status": "BLOCKED", "error": str(exc)}

    return {"checkstyle": style, "spotless": scan_spotless(root, files)}


def scan_spotless(root, files):
    groups = defaultdict(list)
    skipped = []
    for name in files:
        for folder in Path(name).parents:
            pom = root / folder / "pom.xml"
            if pom.is_file():
                groups[pom].append(root / name)
                break
        else:
            skipped.append(name)
    violations, errors = [], []
    for pom, paths in groups.items():
        module = str(pom.relative_to(root))
        try:
            for details in run_module(pom, paths):
                violations.append({"pom": module, "details": details})
        except Exception as exc:
            # A dependency or infrastructure failure is not a formatting violation.
            reason = str(exc)
            if isinstance(exc, subprocess.CalledProcessError) and exc.stdout:
                reason = next((s for s in exc.stdout.splitlines() if "[ERROR]" in s), reason)
            errors.append({"pom": module, "error": reason[:500]})
    status = "FINDINGS" if violations else "CLEAN"
    if not groups:
        status = "SKIPPED"
    elif len(errors) == len(groups):
        status = "BLOCKED"
    elif errors or skipped:
        status = "PARTIAL"
    return {"status": status, "findings": violations, "skippedNonMaven": skipped, "errors": errors}


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")
    try:
        with tmp:
            json.dump(data, tmp, ensure_ascii=False, indent=2)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def after_checkpoint(workspace, feature, checkpoint):
    if not safe_feature_slug(feature):
        raise ValueError("Invalid feature path")
    directory = get_feature_active_dir(workspace, feature)
    if directory.resolve() != directory:
        raise ValueError("Refusing linked feature output")
    report = directory / "java-checks.json"
    starting = checkpoint == "code_in_progress"
    prior = {}
    if not starting and report.is_file() and not report.is_symlink():
        try:
            saved = json.loads(report.read_text(encoding="utf-8"))
            if saved["checkpoint"] == "code_in_progress" and saved["feature"] == feature:
                prior = saved["repositories"]
        except (OSError, ValueError, KeyError, TypeError):
            # The per-repository missing-baseline warning replaces the invalid report.
            pass
    data = {"feature": feature, "checkpoint": checkpoint, "repositories": {}, "errors": []}
    save(report, {**data, "errors": ["Java check has not finished"]})
    try:
        roots, errors = repositories(directory)
    except (OSError, ValueError) as exc:
        roots, errors = {}, [f"Cannot read Code workspace bindings: {exc}"]
    summaries = []
    statuses = set()
    for root, modules in roots.items():
        try:
            head = git(root, "rev-parse", "--verify", "HEAD").decode().strip()
            folders = sorted(p.as_posix() for p in modules)
            if starting:
                dirty = sources(root, modules, head, {})
                data["repositories"][str(root)] = {"base": head, "modules": folders, "dirty": dirty}
                continue
            baseline = prior.get(str(root))
            if not baseline or baseline["modules"] != folders:
                raise ValueError("Missing baseline or changed module scope")
            base = baseline["base"]
            if len(base) not in (40, 64) or any(c not in "0123456789abcdef" for c in base):
                raise ValueError("Invalid baseline")
            files = sources(root, modules, base, baseline["dirty"])
            result = scan(root, files)
            if (head != git(root, "rev-parse", "--verify", "HEAD").decode().strip()
                    or files != sources(root, modules, base, baseline["dirty"])):
                raise ValueError("Java sources changed during check")
            data["repositories"][str(root)] = {"base": base, "head": head, "files": files, **result}
            statuses.update(tool["status"] for tool in result.values())
            summaries.append(f"{root.name} ({len(files)} Java) "
                             f"Checkstyle={result['checkstyle']['status']} Spotless={result['spotless']['status']}")
        except Exception as exc:
            errors.append(f"{root}: {exc}")
    data["errors"] = errors
    save(report, data)
    if starting and not errors:
        return
    status = "success" if "CLEAN" in statuses else "skipped"
    if errors or statuses - {"CLEAN", "SKIPPED"}:
        status = "warning"
    message = " | ".join(summaries + errors + [str(report)])
    append_feature_hook_log(workspace, feature, checkpoint, event_id="java-checks",
                            event_status=status, message=message)
    return message
