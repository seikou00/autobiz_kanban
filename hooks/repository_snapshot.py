#!/usr/bin/env python3
"""Shared Git repository snapshot helpers."""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict

from hooks.git_runtime import git_command


RepositoryMap = Dict[str, Path]
REQUIRED_IGNORED_RUNTIME_PATHS = (".cmbdevclaw/large_tool_results/",)
# Dynamic Workflow owns the complete .cmbdevclaw directory in the host
# repository. Its journals, sidecars, tool streams, and setup marker are
# platform runtime state rather than business-source changes.
PLATFORM_RUNTIME_DIRECTORY = ".cmbdevclaw/"
WORKFLOW_RUNTIME_DIRECTORY = f"{PLATFORM_RUNTIME_DIRECTORY}workflows/"
# Frontend tools also write under subprojects, e.g. web/.frontend/.
# Keep the same directory rules for snapshots, sealing and publication.
RUNTIME_DIRECTORIES = frozenset({PLATFORM_RUNTIME_DIRECTORY.rstrip("/"), ".frontend"})
RUNTIME_PATHSPECS = tuple(f":(glob)**/{name}/**" for name in sorted(RUNTIME_DIRECTORIES))
RUNTIME_EXCLUDES = tuple(f":(exclude,glob)**/{name}/**" for name in sorted(RUNTIME_DIRECTORIES))
FEATURE_ARTIFACT_EXCLUDE = ":(exclude,glob)**/.autobizdevops/**"
INDEX_DEBUG_STAT = re.compile(
    rb"  ctime: (\d+:\d+)\r?\n  mtime: (\d+:\d+)\r?\n  dev: (\d+)\tino: (\d+)\r?\n"
    rb"  uid: (\d+)\tgid: (\d+)\r?\n  size: (\d+)\tflags: ([\da-fA-F]+)\r?\n"
)


class RepositorySnapshotError(ValueError):
    pass


@dataclass
class WorkingTreeInventory:
    dirty: set[str]
    untracked: set[str]
    flagged: set[str]
    filtered: set[str]
    non_regular: set[str]
    index_stats: dict[str, str]


def _run_text(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run Git with a stable text codec on every supported platform.

    Windows commonly reports the active code page as GBK while Git emits UTF-8
    paths.  Relying on ``text=True`` alone therefore makes repositories with
    CJK path segments fail before the actual Git operation is evaluated.
    """
    return subprocess.run(
        git_command("-C", str(repo), *args),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def git_status_porcelain(repo: Path) -> subprocess.CompletedProcess[str]:
    """Return Git status while excluding platform-owned runtime files.

    The exclusion is intentionally narrow.  Any other tracked, untracked, or
    staged business file remains visible and continues to block a merge.
    """
    return _run_text(
        repo,
        "status",
        "--porcelain",
        "--untracked-files=all",
        "--",
        ".",
        *RUNTIME_EXCLUDES,
    )


def resolve_git_root(code_workspace: Path) -> Path:
    completed = _run_text(code_workspace, "rev-parse", "--show-toplevel")
    if completed.returncode != 0 or not completed.stdout.strip():
        # Preserve Git's diagnostic.  Platform worktree failures are otherwise
        # indistinguishable from a caller passing the artifact directory as a
        # code workspace, which led workers to attempt unsafe manual fallback.
        detail = completed.stderr.strip().replace("\n", " ")
        suffix = f":git_exit={completed.returncode}"
        if detail:
            suffix += f":{detail}"
        raise RepositorySnapshotError(f"code_workspace_not_git_repository:{code_workspace}{suffix}")
    return Path(completed.stdout.strip()).resolve()


def current_git_branch(repo: Path) -> str | None:
    """Return the checked-out branch using syntax supported by Git 2.20+.

    ``git branch --show-current`` was only added in Git 2.22.  Native
    worktree verification must also support the older Git bundled with many
    Windows enterprise environments, where ``symbolic-ref`` is available.
    Detached HEAD deliberately returns ``None`` and fails the caller's branch
    equality guard.
    """
    completed = _run_text(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    value = completed.stdout.strip()
    return value if completed.returncode == 0 and value else None


def git_worktree_records(repo: Path) -> list[dict[str, str]]:
    """Read the registry on both Git 2.20 and newer Git installations.

    Prefer NUL fields for arbitrary paths. Older Git rejects that option with
    usage exit 129; only then retry its line-based porcelain format. Capture
    bytes so universal-newline conversion cannot change a NUL-delimited path.
    """
    args = git_command("-C", str(repo), "worktree", "list", "--porcelain")
    result = subprocess.run([*args, "-z"], capture_output=True, check=False)
    separator = "\0"
    if result.returncode == 129:
        result = subprocess.run(args, capture_output=True, check=False)
        separator = "\n"
    if result.returncode:
        detail = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip()
        raise RepositorySnapshotError(f"git_worktree_list_failed:git_exit={result.returncode}:{detail}")
    output = result.stdout.decode("utf-8", errors="surrogateescape")
    records: list[dict[str, str]] = []
    current: dict[str, str] = {}
    allowed = {"worktree", "HEAD", "branch", "bare", "detached", "locked", "prunable"}

    def finish() -> None:
        if not current:
            return
        head = current.get("HEAD", "")
        if (not current.get("worktree")
                or ("bare" not in current and (len(head) not in {40, 64}
                    or any(char not in "0123456789abcdefABCDEF" for char in head)
                    or ("branch" in current) == ("detached" in current)))
                or ("branch" in current and not current["branch"].startswith("refs/heads/"))):
            raise RepositorySnapshotError("git_worktree_list_invalid:incomplete_record")
        records.append(dict(current))
        current.clear()

    for field in output.split(separator):
        if separator == "\n" and field.endswith("\r"):
            field = field[:-1]
        if not field:
            finish()
            continue
        key, _, value = field.partition(" ")
        if key not in allowed or key in current or (key != "worktree" and "worktree" not in current):
            # Ambiguous legacy output must never look like an unregistered
            # target branch, which would permit update-ref on its checkout.
            raise RepositorySnapshotError("git_worktree_list_invalid:ambiguous_record")
        current[key] = value
    finish()
    if not records:
        raise RepositorySnapshotError("git_worktree_list_invalid:empty_registry")
    return records


def resolve_repositories(code_workspaces: Path | list[Path]) -> RepositoryMap:
    values = code_workspaces if isinstance(code_workspaces, list) else [code_workspaces]
    repositories: RepositoryMap = {}
    seen_roots: set[Path] = set()
    for workspace in values:
        root = resolve_git_root(workspace)
        if root in seen_roots:
            continue
        repository_id = root.name
        if repository_id in repositories:
            raise RepositorySnapshotError(f"duplicate_repository_id:{repository_id}")
        repositories[repository_id] = root
        seen_roots.add(root)
    if not repositories:
        raise RepositorySnapshotError("code_workspace_missing")
    return repositories


def unignored_runtime_artifact_paths(
    repo: Path,
    paths: tuple[str, ...] = REQUIRED_IGNORED_RUNTIME_PATHS,
) -> list[str]:
    unignored: list[str] = []
    for raw in paths:
        relative = raw.rstrip("/")
        probe = f"{relative}/.task-runner-ignore-probe"
        completed = _run_text(repo, "check-ignore", "--quiet", "--no-index", "--", probe)
        if completed.returncode == 1:
            unignored.append(raw)
        elif completed.returncode != 0:
            raise RepositorySnapshotError("git_ignore_check_failed")
    return unignored


def hash_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot_pathspec(exclude_feature_artifacts: bool) -> tuple[str, ...]:
    feature_excludes = (FEATURE_ARTIFACT_EXCLUDE,) if exclude_feature_artifacts else ()
    return ("--", ".", *RUNTIME_EXCLUDES, *feature_excludes)


def _run_bytes(repo: Path, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        git_command("--no-optional-locks", "-C", str(repo), *args), input=stdin, capture_output=True, check=False,
    )


def _snapshot_git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    completed = _run_bytes(repo, *args, stdin=stdin)
    if completed.returncode != 0:
        raise RepositorySnapshotError("git_snapshot_failed")
    return completed.stdout


def _decode_path(raw: bytes) -> str:
    return raw.decode("utf-8", errors="surrogateescape")


def _nul_paths(output: bytes) -> set[str]:
    return {_decode_path(raw) for raw in output.split(b"\0") if raw}


def is_snapshot_excluded(path: str, *, exclude_feature_artifacts: bool = False) -> bool:
    directories = path.split("/")[:-1]
    return (not RUNTIME_DIRECTORIES.isdisjoint(directories)
            or (exclude_feature_artifacts and ".autobizdevops" in directories))


def capture_file_snapshot(repo: Path, *, exclude_feature_artifacts: bool = False) -> dict[str, str | None]:
    paths = _nul_paths(_snapshot_git(repo, "ls-files", "-co", "--exclude-standard", "-z",
                                   *_snapshot_pathspec(exclude_feature_artifacts)))
    return {path: hash_file(repo / path) for path in sorted(paths)}


def _untracked_paths(repo: Path, pathspec: tuple[str, ...]) -> set[str]:
    return _nul_paths(_snapshot_git(repo, "ls-files", "-o", "--exclude-standard", "-z", *pathspec))


def capture_untracked_files(repo: Path) -> list[str]:
    return sorted(_untracked_paths(repo, _snapshot_pathspec(False)))


def _index_inventory(output: bytes) -> tuple[dict[str, str], set[str], set[str]]:
    """Parse NUL-terminated names, then Git's separate ASCII stat records."""
    stats: dict[str, str] = {}
    flagged: set[str] = set()
    non_regular: set[str] = set()
    position = 0
    while position < len(output):
        end = output.find(b"\0", position)
        if end < 0:
            raise RepositorySnapshotError("git_snapshot_index_debug_format")
        header, _, raw_path = output[position:end].partition(b"\t")
        fields = header.split(b" ")
        stat = INDEX_DEBUG_STAT.match(output, end + 1)
        if (len(fields) != 4 or not raw_path or stat is None
                or len(fields[0]) != 1 or fields[1] not in {b"100644", b"100755", b"120000", b"160000"}
                or len(fields[2]) not in {40, 64} or fields[3] not in {b"0", b"1", b"2", b"3"}):
            raise RepositorySnapshotError("git_snapshot_index_debug_format")
        tag, mode, _, stage = fields
        path = _decode_path(raw_path)
        if tag == b"S" or tag.islower():
            flagged.add(path)
        if mode in {b"120000", b"160000"} or stage != b"0":
            non_regular.add(path)
        stats[path] = ",".join(value.decode("ascii") for value in stat.groups())
        position = stat.end()
    return stats, flagged, non_regular


def _snapshot_filters(repo: Path, tracked: Collection[str]) -> tuple[set[str], list[str]]:
    if not tracked:
        return set(), []
    configured = _run_bytes(repo, "config", "--null", "--name-only", "--get-regexp",
                            r"^filter\..*\.(clean|process|required)$")
    if configured.returncode not in {0, 1}:
        raise RepositorySnapshotError("git_snapshot_filter_config_failed")
    drivers = {key[len(b"filter."):].rsplit(b".", 1)[0] for key in configured.stdout.split(b"\0") if key}
    # check-attr prints these words both for special states and for literal
    # driver names. Treat an ambiguous value as a driver if configured.
    inactive_values = {b"unspecified", b"unset", b"set", b""} - drivers
    paths = b"".join(path.encode("utf-8", errors="surrogateescape") + b"\0" for path in tracked)
    fields = _snapshot_git(repo, "check-attr", "-z", "--stdin", "filter", stdin=paths).split(b"\0")
    if len(fields) != len(tracked) * 3 + 1 or fields[-1]:
        raise RepositorySnapshotError("git_snapshot_filter_attributes_failed")
    filtered = set()
    overrides = set()
    for raw_path, attribute, value in zip(fields[0::3], fields[1::3], fields[2::3]):
        if attribute != b"filter":
            raise RepositorySnapshotError("git_snapshot_filter_attributes_failed")
        if value not in inactive_values:
            filtered.add(_decode_path(raw_path))
            if value in drivers:
                overrides.add(_decode_path(value))
    options = []
    for driver in sorted(overrides):
        if "=" in driver:
            raise RepositorySnapshotError("git_snapshot_filter_config_failed")
        for setting in ("clean=", "process=", "required=false"):
            options.extend(("-c", f"filter.{driver}.{setting}"))
    return filtered, options


def working_tree_inventory(repo: Path, tracked: Collection[str] | None = None) -> WorkingTreeInventory:
    pathspec = _snapshot_pathspec(True)
    stat_options = ("-c", "core.fsmonitor=false", "-c", "core.trustctime=true", "-c", "core.checkStat=default")
    if tracked is None:
        tracked = _nul_paths(_snapshot_git(repo, *stat_options, "ls-files", "-z", *pathspec))
    filtered, filter_options = _snapshot_filters(repo, tracked)
    completed = _run_bytes(
        repo, *stat_options, "-c", "core.autocrlf=false", "-c", "core.safecrlf=false", *filter_options,
        "diff-files", "--name-only", "--no-renames", "--ignore-submodules=all", "-z", *pathspec,
    )
    # diff-files can report a failed worktree stat on stderr and still exit 0.
    if completed.returncode or completed.stderr:
        raise RepositorySnapshotError("git_snapshot_diff_files_failed")
    # Read the cache after the diff. A concurrent status refresh can hide a
    # normalized change in the diff or show it as a cache delta here.
    stats, flagged, non_regular = _index_inventory(_snapshot_git(
        repo, *stat_options, "ls-files", "-v", "--stage", "--debug", "-z", *pathspec,
    ))
    return WorkingTreeInventory(_nul_paths(completed.stdout), _untracked_paths(repo, pathspec),
                                flagged, filtered, non_regular, stats)


def _worktree_stat(path: Path) -> str | None:
    try:
        stat = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return f"{stat.st_mtime_ns}:{stat.st_ctime_ns}:{stat.st_ino}:{stat.st_size}:{stat.st_mode}"


def recent_worktree_stats(repo: Path, index_stats: dict[str, str], started_seconds: int) -> dict[str, str | None]:
    # Git builds can compare times at whole-second resolution. FAT mtime has
    # two-second granularity, so include the preceding second as well.
    recent = {}
    for name, stat in index_stats.items():
        ctime, mtime, _ = stat.split(",", 2)
        if max(int(ctime.split(":")[0]), int(mtime.split(":")[0])) >= started_seconds - 1:
            recent[name] = _worktree_stat(repo / name)
    return recent


def incremental_file_snapshot(
    repo: Path, baseline: dict[str, str | None], baseline_index_stats: dict[str, str],
    baseline_candidates: Collection[str], additional_candidates: Collection[str],
    baseline_recent_stats: dict[str, str | None],
) -> dict[str, str | None]:
    current = working_tree_inventory(repo, baseline_index_stats.keys())
    if current.index_stats.keys() != baseline_index_stats.keys():
        raise RepositorySnapshotError("git_snapshot_tracked_paths_changed")
    # A status refresh can cache new raw bytes that Git normalizes to the old
    # blob, even though HEAD and all index stage entries stayed unchanged.
    stat_changed = {path for path, stat in current.index_stats.items() if stat != baseline_index_stats[path]}
    candidates = current.dirty | current.untracked | current.flagged | current.filtered | current.non_regular
    candidates.update(stat_changed, baseline_candidates, additional_candidates)
    candidates.update(path for path, stat in baseline_recent_stats.items()
                      if path not in candidates and _worktree_stat(repo / path) != stat)
    live = baseline.copy()
    for path in sorted(candidates):
        if path in current.index_stats or path in current.untracked:
            live[path] = hash_file(repo / path)
        else:
            live.pop(path, None)
    return live


def working_tree_changed_files(repo: Path) -> list[str]:
    """Return every business path differing from ``HEAD`` in this checkout.

    Task runs keep completed tasks' changes uncommitted until a Batch is
    sealed. Use NUL-delimited Git output so CJK and Windows paths remain
    lossless, and add untracked files explicitly.
    """
    completed = _run_bytes(
        repo,
        "diff",
        "--name-only",
        "-z",
        "HEAD",
        *_snapshot_pathspec(False),
    )
    if completed.returncode != 0:
        raise RepositorySnapshotError("git_worktree_status_failed")
    changed = _nul_paths(completed.stdout)
    changed.update(capture_untracked_files(repo))
    return sorted(changed)


def capture_repository_snapshot(repo: Path, *, include_files: bool = True) -> dict[str, Any]:
    """Capture repository identity and, unless disabled, visible file hashes.

    Some callers only need the Git identity (HEAD plus index tree).  Keeping
    that path separate avoids hashing every working-tree file when a durable
    content reference can be recorded from Git instead.
    """
    head = _run_text(repo, "rev-parse", "HEAD")
    index = _run_text(repo, "write-tree")
    if head.returncode != 0:
        # A freshly initialized repository has a valid index and worktree but
        # no commit object yet. Keep a stable, explicit baseline instead of
        # treating the expected unborn HEAD as a broken Git repository.
        branch = _run_text(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
        if branch.returncode != 0 or not branch.stdout.strip():
            raise RepositorySnapshotError("git_snapshot_failed")
        head_commit = f"unborn:{branch.stdout.strip()}"
    else:
        head_commit = head.stdout.strip()
    if index.returncode != 0:
        raise RepositorySnapshotError("git_snapshot_failed")
    snapshot = {
        "headCommit": head_commit,
        "indexTree": index.stdout.strip(),
    }
    if include_files:
        snapshot["files"] = capture_file_snapshot(repo)
    return snapshot


def file_kind(path: str) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in {".md", ".rst", ".txt"}:
        return "docs"
    if suffix in {".json", ".yaml", ".yml", ".toml", ".ini", ".properties"}:
        return "config"
    if "test" in Path(path).parts or Path(path).name.lower().startswith("test"):
        return "test"
    return "source"


def snapshot_changes(
    before: dict[str, str | None],
    after: dict[str, str | None],
) -> list[dict[str, str]]:
    changes: list[dict[str, str]] = []
    deleted = {
        path: digest
        for path, digest in before.items()
        if (path not in after or after.get(path) is None) and isinstance(digest, str)
    }
    created = {
        path: digest
        for path, digest in after.items()
        if path not in before and isinstance(digest, str)
    }
    renamed_from: set[str] = set()
    renamed_to: set[str] = set()
    for old_path, old_digest in sorted(deleted.items()):
        new_path = next(
            (
                candidate
                for candidate, digest in sorted(created.items())
                if candidate not in renamed_to and digest == old_digest
            ),
            None,
        )
        if new_path is None:
            continue
        renamed_from.add(old_path)
        renamed_to.add(new_path)
        changes.append(
            {
                "path": new_path,
                "fromPath": old_path,
                "operation": "renamed",
                "kind": file_kind(new_path),
                "summary": f"Task execution renamed {old_path} to {new_path}",
                "reason": "Detected from matching task run file hashes",
            }
        )
    for path in sorted(set(before) | set(after)):
        if path in renamed_from or path in renamed_to:
            continue
        old = before.get(path)
        new = after.get(path)
        if old == new:
            continue
        if path not in before:
            operation = "created"
        elif path not in after or new is None:
            operation = "deleted"
        else:
            operation = "modified"
        changes.append(
            {
                "path": path,
                "operation": operation,
                "kind": file_kind(path),
                "summary": f"Task execution {operation} {path}",
                "reason": "Detected from the task run Git snapshot",
            }
        )
    return changes
