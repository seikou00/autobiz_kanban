# -*- coding: utf-8 -*-
"""**跑测试 / 编译 + 把产物收进证据目录** —— 不用人抄结论。

**为什么要有它**：以前「跑测试」这件事里，人要做三件机械活 ——
敲命令、盯输出、把 surefire 报告拷进 ``review/evidence/``、再把数字抄进
``unit-test.json``。三件都可能出错，而且错了没人知道。这里把三件都做掉：

1. 按 ``review/test-scope.json`` 里的建议命令**跑**（或用传入的命令）；
2. 把仓库里生成的 **JUnit 报告找出来并合并**到
   ``review/evidence/unit-test.junit.xml``；
3. 从合并后的报告**算计数**写 ``review/evidence/unit-test.json``。

编译同理：跑一次编译命令，输出落 ``review/evidence/compile.txt``
（首行命令、末行 ``exit_code=N`` —— 与收编器 ``parse_compile`` 的约定一致）。

**只认这次跑出来的报告** —— 按文件修改时间过滤，旧报告不凑数；
找不到新报告就说「没拿到」，不拿旧的充数。

只用标准库，**要求 Python 3.7+**。
"""

import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time

from . import cmdutil
from .safewrite import to_text

try:
    import xml.etree.ElementTree as ElementTree
except Exception:  # pragma: no cover - 标准库一定有，兜底而已
    ElementTree = None

# 编译默认超时（秒）—— 编译可能久一点，但不该无限等。
COMPILE_TIMEOUT = 1800
# 测试默认超时（秒）。
TEST_TIMEOUT = 1800
# 找报告时跳过的目录（构建输出目录**不跳** —— surefire 报告就在里面）。
SKIP_DIRS = (".git", "node_modules", ".idea", "__pycache__", ".gradle",
             "venv", ".venv", ".svn")
# 仓库里可能出现的 JUnit 报告位置（相对仓库根，glob 片段）。
REPORT_PATTERNS = (
    "target/surefire-reports/TEST-*.xml",
    # ``mvn verify`` 的集成测试由 failsafe 写这里 —— 漏掉会让集成测试
    # 明明跑了却表现为「没有报告 → incomplete」。
    "target/failsafe-reports/TEST-*.xml",
    "build/test-results/test/TEST-*.xml",
    "build/test-results/test/*.xml",
    "build/test-results/*.xml",
    "reports/junit*.xml",
    "test-results/junit*.xml",
    "pytest-report.xml",
    "junit.xml",
)

#: **进程内的仓库指纹缓存** —— 孤儿核对要用 ``HEAD + git status`` 的指纹，
#: 但指纹本身就是缓存键：不先跑 git 就没法命中缓存。
#: TTL 60 秒 —— 只覆盖「同一轮测试里的连续几次调用」这个窗口。
_REPO_FINGERPRINT_MEMO = {}
_REPO_FINGERPRINT_TTL = 60.0
_REPO_FINGERPRINT_LOCK = threading.Lock()


def evidence_dir(feature_dir):
    return os.path.join(feature_dir, "review", "evidence")


def _read_json(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return None
    try:
        return json.load(handle)
    except Exception:
        return None
    finally:
        handle.close()


def _write_json(path, payload):
    from . import safewrite
    safewrite.atomic_write_json(path, payload)


def _write_text(path, text):
    from . import safewrite
    safewrite.atomic_write_text(path, text)


# ── 找报告 ────────────────────────────────────────────────────────────────


#: 构建输出目录 —— 只下钻已知的报告子目录，不遍历 classes/libs/dependency 等大目录。
_BUILD_REPORT_SUBDIRS = {
    "target": ("surefire-reports", "failsafe-reports"),
    "build": ("test-results",),
}
#: 报告不会长在这些目录里 —— 窄扫描剪掉；找不到任何报告时再全量兜底。
_SCAN_PRUNE_DIRS = frozenset(SKIP_DIRS) | frozenset((
    "src", "dist", "out", "public", "static", "coverage",
    ".next", ".nuxt", ".cache", "logs", "tmp", ".autobizdevops",
))


def _add_report_file(found, repo_root, absolute):
    relative = os.path.relpath(absolute, repo_root).replace("\\", "/")
    if any(_match_pattern(relative, pattern) for pattern in REPORT_PATTERNS):
        try:
            mtime = os.path.getmtime(absolute)
        except Exception:
            mtime = 0.0
        found.append((relative, mtime))


def _collect_report_dir(found, repo_root, directory):
    if not os.path.isdir(directory):
        return
    for root, dirs, files in os.walk(directory):
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
        for name in files:
            if name.lower().endswith(".xml"):
                _add_report_file(found, repo_root, os.path.join(root, name))


def _full_walk_report_files(repo_root):
    """全仓遍历兜底 —— 只在窄扫描一个报告都没找到时用。"""
    found = []
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
        for name in files:
            if name.lower().endswith(".xml"):
                _add_report_file(found, repo_root, os.path.join(root, name))
    return found


def _walk_report_files_with_mtime(repo_root):
    """仓库里所有可能的 JUnit 报告 → ``[(相对路径, 修改时间), …]``。

    **窄扫描**：只走源目录 + 已知报告子目录（``target/surefire-reports``、
    ``target/failsafe-reports``、``build/test-results``、``reports``、
    ``test-results``），跳过 ``src`` 等不可能产报告的目录，不再把每个
    ``target/classes``、``build/libs`` 全走一遍。窄扫描无结果时回退全仓。
    """
    found = []
    if not repo_root or not os.path.isdir(repo_root):
        return found
    for root, dirs, files in os.walk(repo_root):
        pruned = []
        for name in dirs:
            if name in SKIP_DIRS or name in _SCAN_PRUNE_DIRS:
                continue
            if name in _BUILD_REPORT_SUBDIRS:
                for sub in _BUILD_REPORT_SUBDIRS[name]:
                    _collect_report_dir(found, repo_root,
                                        os.path.join(root, name, sub))
                continue
            if name in ("reports", "test-results"):
                _collect_report_dir(found, repo_root, os.path.join(root, name))
                continue
            pruned.append(name)
        dirs[:] = pruned
        for name in files:
            if name.lower().endswith(".xml"):
                _add_report_file(found, repo_root, os.path.join(root, name))
    if not found:
        return _full_walk_report_files(repo_root)
    return found


def _walk_report_files(repo_root):
    """仓库里所有可能是 JUnit 报告的文件（相对路径）。"""
    return [relative for relative, _ in _walk_report_files_with_mtime(repo_root)]


def _report_snapshot(repo_root, extra_paths=None):
    """报告路径与修改时间快照 → 单条命令结束后识别它新写的报告。"""
    found = dict(_walk_report_files_with_mtime(repo_root))
    return _snapshot_with(fallback=found, repo_root=repo_root,
                          extra_paths=extra_paths)


def _snapshot_with(fallback, repo_root, extra_paths=None):
    """在走查结果上补上「配置里指定的报告路径」。

    ``fallback`` 是走查得到的 ``{相对路径: 修改时间}``；这里只补文件 ——
    补进来的路径也要参与 before/after 差集（命令配置里指定的报告目录
    不一定能被走查命中）。
    """
    found = dict(fallback or {})
    for path in extra_paths or []:
        try:
            absolute = os.path.abspath(path)
            relative = os.path.relpath(absolute, repo_root).replace("\\", "/")
            if relative == ".." or relative.startswith("../"):
                continue
            if os.path.isfile(absolute):
                found[relative] = os.path.getmtime(absolute)
        except Exception:
            continue
    return found


def collect_report_files_split(repo_root, since=None):
    """一次遍历分出两份清单 → ``(这次跑出来的, 旧的)``（绝对路径 / 相对路径）。

    ``since`` 是开始时间（时间戳）—— **比它旧的报告不算这次跑出来的**。
    """
    fresh = []
    stale = []
    for relative, mtime in _walk_report_files_with_mtime(repo_root):
        absolute = os.path.join(repo_root, relative.replace("/", os.sep))
        if since is None:
            fresh.append(absolute)
            continue
        try:
            if mtime < since - 1:
                stale.append(relative)
            else:
                fresh.append(absolute)
        except Exception:
            continue
    return fresh, stale


def _match_pattern(relative, pattern):
    """相对路径是否命中一个 glob 片段（``**`` 跨目录）。

    自己转成正则 —— ``fnmatch`` 的 ``*`` 会跨 ``/``，那样
    ``target/surefire-reports/TEST-x.xml`` 会误配到别的目录。

    **片段按「路径后缀」匹配** —— 报告文件多在模块目录下
    （``ruoyi-admin/target/surefire-reports/TEST-x.xml``），
    所以前面几层目录不参与匹配。
    """
    import re
    parts = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            if pattern[index:index + 2] == "**":
                parts.append(u".*")
                index += 2
                continue
            parts.append(u"[^/]*")
            index += 1
            continue
        if char == "?":
            parts.append(u"[^/]")
            index += 1
            continue
        parts.append(re.escape(char))
        index += 1
    expression = u"^(?:.*/)?" + u"".join(parts) + u"$"
    try:
        return re.match(expression, relative) is not None
    except Exception:
        return False


def collect_report_files(repo_root, since=None):
    """这次跑出来的 JUnit 报告文件（绝对路径）。

    ``since`` 是开始时间（时间戳）—— **比它旧的报告不算这次跑出来的**。
    """
    fresh, _ = collect_report_files_split(repo_root, since)
    return fresh


def stale_report_files(repo_root, since=None):
    """仓库里有、但不是这次跑出来的报告（**只提示，不收编**）。"""
    _, stale = collect_report_files_split(repo_root, since)
    return stale


# ── 合并 JUnit ────────────────────────────────────────────────────────────


def merge_junit(paths):
    """把多个 JUnit 文件合并成一份 ``<testsuites>`` → XML 文本。

    解析不了就返回 ``None`` —— **不拿半个结果充数**。
    """
    if not paths or ElementTree is None:
        return None
    suites = []
    for path in paths:
        try:
            handle = io.open(path, encoding="utf-8", errors="replace")
        except Exception:
            continue
        try:
            text = handle.read()
        finally:
            handle.close()
        if not text.strip():
            continue
        try:
            root = ElementTree.fromstring(text.encode("utf-8")
                                          if not isinstance(text, bytes)
                                          else text)
        except Exception:
            continue
        tag = (root.tag or "").split("}")[-1]
        if tag == "testsuite":
            suites.append(root)
        elif tag == "testsuites":
            for item in root:
                if (item.tag or "").split("}")[-1] == "testsuite":
                    suites.append(item)
    if not suites:
        return None
    merged = ElementTree.Element("testsuites")
    total = failures = errors = skipped = 0
    for suite in suites:
        try:
            total += int(suite.get("tests") or 0)
            failures += int(suite.get("failures") or 0)
            errors += int(suite.get("errors") or 0)
            skipped += int(suite.get("skipped") or 0)
        except Exception:
            pass
        merged.append(suite)
    merged.set("tests", str(total))
    merged.set("failures", str(failures))
    merged.set("errors", str(errors))
    merged.set("skipped", str(skipped))
    try:
        import tempfile
        handle = tempfile.NamedTemporaryFile(prefix="junit-merge-", suffix=".xml",
                                             delete=False)
        try:
            # **得包一层 ElementTree** —— 裸 Element 不能写文件。
            ElementTree.ElementTree(merged).write(handle, encoding="utf-8",
                                                  xml_declaration=True)
        finally:
            handle.close()
        with io.open(handle.name, encoding="utf-8") as reader:
            text = reader.read()
        os.remove(handle.name)
    except Exception:
        return None
    return text


def counts_from_junit(paths):
    """从报告文件算出计数 → ``{"total", "passed", "failed", "skipped"}``。"""
    from . import evidence as review_evidence
    text = merge_junit(paths)
    if not text:
        return None
    return review_evidence.parse_junit(text)


# ── 孤儿报告（源码已经不在了）───────────────────────────────────────────

# 仓库扫描护栏 —— 与 ``callgraph`` 同一口径（太大就**明说不查**）
ORPHAN_MAX_FILES = 4000
ORPHAN_MAX_BYTES = 40 * 1024 * 1024


def _report_class_names(path):
    """一份 JUnit 报告里的测试类名 → ``[简单类名, …]``。

    surefire 的 ``TEST-x.xml`` 里类名可能出现在 ``<testsuite name=…>``
    或 ``<testcase classname=…>`` —— 两处都认。
    """
    if ElementTree is None:
        return []
    try:
        handle = io.open(path, encoding="utf-8", errors="replace")
    except Exception:
        return []
    try:
        text = handle.read()
    finally:
        handle.close()
    if not text.strip():
        return []
    try:
        root = ElementTree.fromstring(text.encode("utf-8")
                                      if not isinstance(text, bytes) else text)
    except Exception:
        return []
    names = []
    for element in root.iter():
        tag = (element.tag or "").split("}")[-1]
        if tag not in ("testsuite", "testcase"):
            continue
        for attribute in ("classname", "name"):
            value = (element.get(attribute) or "").strip()
            if not value or "." not in value:
                continue
            simple = value.rsplit(".", 1)[-1]
            if simple and simple not in names:
                names.append(simple)
    return names


# ── 「测试类被静默跳过」的识别 ──────────────────────────────────────────
#
# **JUnit 4 遇上 JUnit Platform provider 会被静默跳过** ——
# 缺 ``junit-vintage-engine`` 时，surefire 只认 JUnit 5 的 ``@Test``，
# ``@RunWith(JUnit4.class)`` 的类**一次都不执行**，而因为
# ``failIfNoTests=false``，结果表现为「成功但 0 条」。
#
# **光看计数看不出来** —— 12 条单测全绿 + 另一个类被跳过，
# 计数仍然是「12 通过 / 0 失败」。所以这里按**命令 + 模块 + 选择器**对账，
# 不让 B 模块的报告冒充 A 模块的点名测试已经执行。


def _requested_test_selectors(command):
    """Maven ``-Dtest=`` 选择器 → ``(选择器列表, 是否可靠解析)``。

    支持 FQCN、简单类名、``Class#method`` 与 ``*`` / ``?`` 通配符。
    正则/排除/多方法等无法可靠核对的语法直接不判，**不猜**。
    """
    if not command:
        return [], True
    argv = cmdutil.split_command(command)
    if not argv or os.path.basename(argv[0]).lower() not in ("mvn", "mvn.cmd", "mvnw", "mvnw.cmd"):
        return [], True
    selectors = []
    found = False
    for token in argv:
        if not token.startswith("-Dtest"):
            continue
        found = True
        if not token.startswith("-Dtest="):
            return [], False
        for item in token[len("-Dtest="):].split(","):
            item = item.strip()
            if not item:
                continue
            class_name, separator, method = item.partition("#")
            if (not class_name or "/" in class_name or "\\" in class_name
                    or "%regex" in item or "!" in item
                    or (separator and (not method or "+" in method))):
                return [], False
            if item not in selectors:
                selectors.append(item)
    return selectors, found


def _requested_test_classes(command):
    """兼容旧调用：返回 ``-Dtest=`` 的原始选择器（保留方法后缀）。"""
    selectors, reliable = _requested_test_selectors(command)
    return selectors if reliable else []


def _matches_filter(name, pattern):
    """名字是否命中过滤器模式（支持 ``*`` / ``?``，全串匹配）。"""
    if not name or not pattern:
        return False
    if "*" not in pattern and "?" not in pattern:
        return name == pattern
    regex = re.escape(pattern).replace("\\*", ".*").replace("\\?", ".")
    try:
        return re.match("^%s$" % regex, name) is not None
    except Exception:
        return False


def _report_test_cases(path):
    """JUnit 报告里的 ``(classname, method)`` → ``(用例列表, 是否解析成功)``。"""
    if ElementTree is None:
        return [], False
    try:
        handle = io.open(path, encoding="utf-8", errors="replace")
    except Exception:
        return [], False
    try:
        text = handle.read()
    finally:
        handle.close()
    if not text.strip():
        return [], False
    try:
        root = ElementTree.fromstring(text.encode("utf-8"))
    except Exception:
        return [], False
    cases = []
    suite_names = [(element.get("name") or "").strip() for element in root.iter()
                   if _xml_tag(element) == "testsuite"]
    for element in root.iter():
        if _xml_tag(element) != "testcase":
            continue
        classname = (element.get("classname") or "").strip()
        if not classname:
            # 部分 provider 只把类名写在 testsuite name 上。
            classname = next((name for name in reversed(suite_names)
                              if "." in name or "$" in name), "")
        method = (element.get("name") or "").strip()
        if classname and method:
            cases.append({"classname": classname, "name": method})
    return cases, True


def _xml_tag(element):
    return (element.tag or "").split("}")[-1]


def _selector_matches(selector, case):
    class_pattern, separator, method_pattern = selector.partition("#")
    classname = case.get("classname") or ""
    if "." in class_pattern:
        class_matches = _matches_filter(classname, class_pattern)
    else:
        class_matches = _matches_filter(classname.rsplit(".", 1)[-1], class_pattern)
    if not class_matches:
        return False
    if not separator:
        return True
    method = case.get("name") or ""
    # JUnit 参数化用例常写成 method[0]；精确方法选择也要能对上。
    candidates = [method]
    if "[" in method:
        candidates.append(method.split("[", 1)[0])
    return any(_matches_filter(candidate, method_pattern) for candidate in candidates)


def _normalise_module(repo_root, path):
    try:
        absolute = os.path.abspath(path)
        root = os.path.abspath(repo_root)
        if absolute != root and not absolute.startswith(root + os.sep):
            return None
        relative = os.path.relpath(absolute, root).replace("\\", "/")
        return "" if relative == "." else relative
    except Exception:
        return None


def _direct_pom_child(root, tag):
    """POM 的直接子元素 —— 不把插件配置里的同名标签当成 reactor/module。"""
    for element in list(root):
        if _xml_tag(element) == tag:
            return element
    return None


def _pom_module_paths(pom_path):
    """当前 POM 直接声明的 reactor 模块；带无法静态确定边界的 profile 时不猜。"""
    try:
        root = ElementTree.parse(pom_path).getroot()
    except Exception:
        return None
    if _xml_tag(root) != "project":
        return None
    profiles = _direct_pom_child(root, "profiles")
    if profiles is not None:
        for profile in list(profiles):
            if _xml_tag(profile) != "profile":
                continue
            modules = _direct_pom_child(profile, "modules")
            if modules is not None and any(_xml_tag(item) == "module"
                                           for item in list(modules)):
                # 是否激活 profile 取决于 Maven 参数/环境，静态扫描不能确定。
                return None
    modules = _direct_pom_child(root, "modules")
    if modules is None:
        return []
    paths = []
    for element in list(modules):
        if _xml_tag(element) != "module":
            continue
        path = (element.text or "").strip()
        if not path:
            return None
        paths.append(path)
    return paths


def _reactor_modules(repo_root, pom_path):
    """递归解析 ``-f``/根 POM 的 reactor → ``(是否可靠, 模块目录列表)``。

    根 POM 聚合 parent、parent 再聚合 app 时，边界是
    ``["", "parent", "parent/app"]``。模块 POM 缺失/损坏、路径越界、循环或
    profile 动态模块都返回 ``(False, [])``，不拿部分边界猜报告归属。
    """
    modules = []
    visiting = set()
    visited = set()

    def visit(path):
        absolute = os.path.abspath(path)
        module = _normalise_module(repo_root, os.path.dirname(absolute))
        if module is None or module in visiting or not os.path.isfile(absolute):
            return False
        if module in visited:
            return True
        visiting.add(module)
        children = _pom_module_paths(absolute)
        if children is None:
            visiting.remove(module)
            return False
        modules.append(module)
        base = os.path.dirname(absolute)
        for child in children:
            if not visit(os.path.join(base, child.replace("/", os.sep), "pom.xml")):
                visiting.remove(module)
                return False
        visiting.remove(module)
        visited.add(module)
        return len(modules) <= 200

    if not visit(os.path.abspath(pom_path)):
        return False, []
    return True, modules


def _pom_artifact_module(repo_root, artifact_id, reactor=""):
    """``-pl :artifactId`` → reactor 内唯一的本地 POM 目录；不猜重名/坏边界。"""
    if not artifact_id or not repo_root or not os.path.isdir(repo_root):
        return None
    base = os.path.join(repo_root, reactor.replace("/", os.sep)) if reactor else repo_root
    known, modules = _reactor_modules(repo_root, os.path.join(base, "pom.xml"))
    if not known:
        return None
    matches = []
    for module in modules:
        directory = os.path.join(repo_root, module.replace("/", os.sep))
        try:
            pom = ElementTree.parse(os.path.join(directory, "pom.xml")).getroot()
        except Exception:
            return None
        element = _direct_pom_child(pom, "artifactId")
        if element is not None and (element.text or "").strip() == artifact_id:
            matches.append(module)
    return matches[0] if len(matches) == 1 else None


def _maven_command_modules(repo_root, command):
    """命令实际点名的 Maven 模块 → ``(是否可靠, 模块目录列表)``。

    只认 ``-f`` / ``-pl`` 明确的模块；``-am`` 带进来的依赖模块不算目标。
    无模块参数时从指定 POM 的**递归 reactor** 确定边界；无法映射的 artifactId
    或缺失/损坏/动态边界的 POM 返回 ``(False, [])``。
    """
    argv = cmdutil.split_command(command or "")
    if not argv or os.path.basename(argv[0]).lower() not in ("mvn", "mvn.cmd", "mvnw", "mvnw.cmd"):
        return False, []
    pom_file = None
    projects = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in ("-f", "--file") and index + 1 < len(argv):
            pom_file = argv[index + 1]
            index += 2
            continue
        if token == "-pl" and index + 1 < len(argv):
            projects.extend(item.strip() for item in argv[index + 1].split(",") if item.strip())
            index += 2
            continue
        index += 1
    if not pom_file and not projects:
        return _reactor_modules(repo_root, os.path.join(repo_root, "pom.xml"))
    if pom_file:
        pom_path = pom_file if os.path.isabs(pom_file) else os.path.join(repo_root, pom_file)
        reactor = _normalise_module(repo_root, os.path.dirname(os.path.abspath(pom_path)))
        if reactor is None or not os.path.isfile(pom_path):
            return False, []
        if not projects:
            return _reactor_modules(repo_root, pom_path)
    else:
        reactor = ""
    modules = []
    for project in projects:
        if project.startswith("!") or project in ("...", ".."):
            return False, []
        if project.startswith(":"):
            # ``_pom_artifact_module`` 已按 repo_root 归一化，不能再次拼 reactor。
            module = _pom_artifact_module(repo_root, project[1:], reactor)
        else:
            module = _normalise_module(repo_root, os.path.join(repo_root, reactor, project))
        if module is None:
            return False, []
        if module not in modules:
            modules.append(module)
    return True, modules or [reactor]


def _report_module(repo_root, path):
    """``app/target/surefire-reports/TEST-x.xml`` → ``app``。"""
    if not repo_root or not path:
        return None
    try:
        relative = os.path.relpath(path, repo_root).replace("\\", "/")
    except Exception:
        return None
    if relative == ".." or relative.startswith("../"):
        return None
    parts = relative.split("/")
    for marker in ("target", "build"):
        if marker in parts:
            index = parts.index(marker)
            return "/".join(parts[:index])
    return None


def detect_silent_skips(repo_root, commands, report_paths):
    """**命令点名要跑、但对应模块报告里没有的选择器** → ``(列表, 说明)``。

    对账口径：每条 Maven 命令的 ``-Dtest=`` → **该命令目标模块**的新报告。
    支持 FQCN、简单类名、``Class#method`` 与通配符；参数化方法的 ``[n]``
    后缀可匹配。模块/选择器无法可靠解析时**不报**，不跨命令借用报告。
    """
    requested = []
    for command in commands or []:
        selectors, reliable = _requested_test_selectors(command)
        if not reliable or not selectors:
            continue
        known_modules, modules = _maven_command_modules(repo_root, command)
        requested.append({"command": command, "selectors": selectors,
                          "knownModules": known_modules, "modules": modules})
    if not requested:
        return [], u""

    reports = []
    for path in report_paths or []:
        absolute = path if os.path.isabs(path) else os.path.join(repo_root, path)
        cases, parsed = _report_test_cases(absolute)
        reports.append({"path": absolute, "cases": cases, "parsed": parsed,
                        "module": _report_module(repo_root, absolute)})
    skipped = []
    for index, entry in enumerate(requested):
        if not entry["knownModules"]:
            # 模块边界无法可靠解析时不猜，哪怕只有一条命令。
            continue
        if any(other is not entry and set(entry["modules"]) & set(other["modules"])
               for other in requested):
            # 同一份全局报告可能被多条同模块命令改写，无法可靠归属；
            # run_tests 会逐命令传入快照，所以不会走这个保守分支。
            continue
        relevant = []
        uncertain = False
        for report in reports:
            if report["module"] is None:
                uncertain = True
                continue
            if report["module"] not in entry["modules"]:
                continue
            if not report["parsed"]:
                uncertain = True
                continue
            relevant.extend(report["cases"])
        if uncertain:
            continue
        for selector in entry["selectors"]:
            if not any(_selector_matches(selector, case) for case in relevant):
                skipped.append(selector)
    skipped = _unique(skipped)
    if not skipped:
        return [], u""
    note = (u"**%d 个测试选择被静默跳过**（命令用 -Dtest= 点名了它们，"
            u"但对应模块的本次报告里没有）：%s\n"
            u"  常见原因：JUnit 4 的 ``@RunWith(JUnit4.class)`` 遇上 "
            u"junit-platform-surefire-provider（缺 ``junit-vintage-engine``）"
            u"→ 不会被执行，却因 ``failIfNoTests=false`` 表现为「成功但 0 条」。\n"
            u"  **核对**：`mvn -o dependency:tree -Dincludes=org.junit.vintage:"
            u"junit-vintage-engine`；没有它就**不算跑过**。"
            % (len(skipped), u"、".join(skipped[:10])))
    return skipped, note



def _repo_class_cache_path(repo_root):
    key = hashlib.md5(os.path.abspath(repo_root).encode("utf-8")).hexdigest()[:16]
    return os.path.join(tempfile.gettempdir(), "autobizdevops-testclass-%s.json" % key)


def _repo_git_fingerprint(repo_root):
    """HEAD + 工作区状态指纹 —— 测试类文件名集合变了它就会变。

    **进程内缓存**（TTL 60 秒）—— 这个指纹的**缓存键就是它自己**，
    所以「不先跑一次 git 就没法命中缓存」：孤儿核对一条命令要问好几次，
    每次都重跑两次 git 太贵。这里按仓库路径记一份，短期复用。
    """
    key = os.path.normcase(os.path.abspath(repo_root or ""))
    now = time.time()
    with _REPO_FINGERPRINT_LOCK:
        cached = _REPO_FINGERPRINT_MEMO.get(key)
    if cached and (now - float(cached.get("at") or 0)) <= _REPO_FINGERPRINT_TTL:
        return cached.get("fingerprint") or ""
    fingerprint = _compute_repo_git_fingerprint(repo_root)
    with _REPO_FINGERPRINT_LOCK:
        _REPO_FINGERPRINT_MEMO[key] = {"at": now, "fingerprint": fingerprint}
    return fingerprint


def _compute_repo_git_fingerprint(repo_root):
    """真算一次 ``HEAD + git status`` 的指纹。"""
    head = cmdutil.run_argv(["git", "-C", repo_root, "rev-parse", "HEAD"], timeout=10)
    if head.get("exitCode") != 0:
        return ""
    status = cmdutil.run_argv(
        ["git", "-C", repo_root, "status", "--porcelain", "-z", "--untracked-files=all"],
        timeout=20)
    if status.get("exitCode") != 0:
        return ""
    raw = (head.get("output") or "") + "\0" + (status.get("output") or "")
    return hashlib.sha256(raw.encode("utf-8", "surrogateescape")).hexdigest()


def _repo_test_class_names(repo_root):
    """仓库里所有测试类源码的文件名（不含扩展名）→ 集合。

    返回 ``(名字集合, 是否查全了)`` —— ``是否查全了=False`` 表示仓库太大，
    **这一轮就不做孤儿核对**（宁可不算，也不乱算）。

    结果按「仓库 HEAD + git status 指纹」缓存到临时目录，同一轮里每条
    测试命令不再重扫全部 ``.java/.kt`` 文件。
    """
    names = set()
    if not repo_root or not os.path.isdir(repo_root):
        return names, False
    fingerprint = _repo_git_fingerprint(repo_root)
    cache_path = _repo_class_cache_path(repo_root) if fingerprint else ""
    if cache_path:
        try:
            with io.open(cache_path, encoding="utf-8") as handle:
                cached = json.load(handle)
            if isinstance(cached, dict) and cached.get("fingerprint") == fingerprint:
                return set(cached.get("names") or []), bool(cached.get("complete"))
        except (IOError, OSError, ValueError):
            pass
    count = 0
    total = 0
    complete = True
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
        for name in files:
            if not name.lower().endswith((".java", ".kt")):
                continue
            count += 1
            total += len(name)
            if count > ORPHAN_MAX_FILES or total > ORPHAN_MAX_BYTES:
                complete = False
                break
            names.add(name.rsplit(".", 1)[0])
        if not complete:
            break
    if cache_path:
        try:
            payload = {"fingerprint": fingerprint, "complete": complete,
                       "names": sorted(names) if complete else []}
            temp = cache_path + ".tmp"
            with io.open(temp, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False))
            os.replace(temp, cache_path)
        except (IOError, OSError, ValueError):
            pass
    return names if complete else set(), complete


def _jvm_report_path(repo_root, path):
    """孤儿源码核对只适用于 Surefire/Gradle 的 JVM 报告。"""
    try:
        relative = os.path.relpath(path, repo_root).replace("\\", "/")
    except Exception:
        return False
    return (relative.startswith("target/surefire-reports/")
            or "/target/surefire-reports/" in "/" + relative
            or relative.startswith("build/test-results/")
            or "/build/test-results/" in "/" + relative)


def split_orphan_reports(repo_root, report_paths):
    """把报告分成「有源码的」与「孤儿」→ ``(留着的, 孤儿列表, 说明)``。

    ## 为什么要有它

    探针类（比如临时造的 ``AutodevDataProbe``）的 surefire 报告是**本轮新
    生成**的 —— 按修改时间过滤挡不住它 → 收编成「30 通过」，与业务总结的
    「1 通过」打架（**假绿**）。旧报告（源码早就删了）同理。

    **判据是「这个测试类在仓库里还有没有源码」** —— 插件自己去核对，
    不靠 agent 自觉删干净。

    仓库太大 → **不核对**并说明（不假装核对过）。
    """
    orphans = []
    if not report_paths:
        return [], [], ""
    names, complete = _repo_test_class_names(repo_root)
    if not complete:
        return list(report_paths), [], (
            u"仓库太大（超过 %d 个文件 / %d MB），**没做孤儿报告核对** —— "
            u"报告按原样收编" % (ORPHAN_MAX_FILES, ORPHAN_MAX_BYTES // (1024 * 1024)))
    kept = []
    for path in report_paths:
        if not _jvm_report_path(repo_root, path):
            # pytest/Jest 等也产 JUnit XML，但类名不对应 Java/Kotlin 文件名；
            # 不能套用 JVM 孤儿报告规则把它们误删。
            kept.append(path)
            continue
        classes = _report_class_names(path)
        if not classes:
            # **认不出测试类** → 不乱判（收编，但会提示）
            kept.append(path)
            continue
        if all(name in names for name in classes):
            kept.append(path)
            continue
        orphans.append({
            "file": path,
            "classes": classes,
            "reason": u"仓库里找不到这些测试类的源码（可能是旧报告或临时探针）",
        })
    return kept, orphans, ""


# ── 落证据 ────────────────────────────────────────────────────────────────


def write_unit_test_evidence(feature_dir, report_paths, ignored=None,
                             silent_skips=None, silent_skip_note="", records=None,
                             empty_test_run=False, zero_case_commands=None,
                             no_report_commands=None,
                             report_not_configured_commands=None,
                             counts_not_verifiable_commands=None,
                             name="unit-test"):
    """把报告收进证据目录 → ``(counts, written_paths)``。

    有 XML 就落 XML（收编器认它），并另落一份 ``unit-test.json`` 计数。
    即使没有报告，只要有点名缺失/零用例等执行事实，也写 JSON —— 不能让
    ``silentSkips`` 只停留在内存或 test-runs.json 里。

    ``ignored`` —— **被忽略的孤儿报告**（源码已经不在了）→ 落进
    ``unit-test.json`` 的 ``ignoredReports``，**不计入计数**。没有可核对计数时
    计数字段写 ``null``，并标记 ``countsVerifiable=false``，不伪装成零用例。

    ``name`` —— 落盘文件名（不含扩展名）。**并发跑多个单测节点时每个节点要一个
    自己的名字**，否则两个进程同时写 ``unit-test.json``，后写的把先写的证据抹掉。
    """
    from . import safewrite
    directory = evidence_dir(feature_dir)
    written = []
    counts = None
    text = merge_junit(report_paths)
    if text:
        xml_path = os.path.join(directory, "%s.junit.xml" % name)
        try:
            safewrite.atomic_write_text(xml_path, text)
            written.append(xml_path)
            counts = review_evidence_parse(text)
        except Exception:
            counts = None
    if counts is None:
        counts = counts_from_junit(report_paths)
    silent_skips = list(silent_skips or [])
    zero_case_commands = list(zero_case_commands or [])
    no_report_commands = list(no_report_commands or [])
    report_not_configured_commands = list(report_not_configured_commands or [])
    counts_not_verifiable_commands = list(counts_not_verifiable_commands or [])
    if counts or silent_skips or records is not None or empty_test_run:
        json_path = os.path.join(directory, "%s.json" % name)
        payload = {"total": (counts or {}).get("total"),
                   "passed": (counts or {}).get("passed"),
                   "failed": (counts or {}).get("failed"),
                   "skipped": (counts or {}).get("skipped")}
        if ignored:
            payload["ignoredReports"] = ignored
        if silent_skips or silent_skip_note:
            payload["silentSkips"] = silent_skips
            payload["silentSkipNote"] = silent_skip_note
        if records is not None:
            payload["emptyTestRun"] = bool(empty_test_run)
            payload["zeroCaseCommands"] = zero_case_commands
            payload["noReportCommands"] = no_report_commands
            payload["reportNotConfiguredCommands"] = report_not_configured_commands
            payload["countsNotVerifiableCommands"] = counts_not_verifiable_commands
            payload["countsVerifiable"] = bool(counts) and not (
                report_not_configured_commands or counts_not_verifiable_commands)
            payload["commands"] = [{
                "command": item.get("command") or "",
                "exitCode": item.get("exitCode"),
                "timedOut": bool(item.get("timedOut")),
                "rejected": bool(item.get("rejected")),
                "skipped": bool(item.get("skipped")),
                "zeroTests": bool(item.get("zeroTests")),
                "reportConfigured": bool(item.get("reportConfigured")),
                "countsVerifiable": bool(item.get("countsVerifiable")),
                "reportFiles": item.get("reportFiles") or [],
                "mavenTestMap": item.get("mavenTestMap") or [],
            } for item in records]
            bad_command = any(item.get("rejected") or item.get("skipped")
                              or item.get("timedOut") or item.get("killed")
                              or item.get("exitCode") not in (0,)
                              for item in records)
            if bad_command or (counts and counts.get("failed")):
                payload["outcome"] = "failed"
            elif (not records or empty_test_run or silent_skips or no_report_commands
                  or report_not_configured_commands or counts_not_verifiable_commands):
                payload["outcome"] = "incomplete"
            else:
                payload["outcome"] = "passed"
        try:
            _write_json(json_path, payload)
            written.append(json_path)
        except Exception:
            pass
    return counts, written


def review_evidence_parse(text):
    """``parse_junit`` 的薄包装（避免上面的导入写成局部变量）。"""
    from . import evidence as review_evidence
    return review_evidence.parse_junit(text)


def write_compile_evidence(feature_dir, command, exit_code, output="", records=None,
                           name="compile"):
    """编译结论 → ``review/evidence/<name>.txt``。

    单命令保持旧格式；多命令按输入顺序分段，末行是聚合 ``exit_code=N``。
    """
    directory = evidence_dir(feature_dir)
    path = os.path.join(directory, "%s.txt" % name)
    if not records or len(records) <= 1:
        body = u"%s\n%s\nexit_code=%s\n" % (to_text(command),
                                          to_text(output).rstrip(),
                                          exit_code if exit_code is not None else "none")
    else:
        sections = []
        for item in records:
            code = item.get("exitCode")
            sections.append(u"%s\ncwd=%s\n%s\nexit_code=%s\n"
                            u"timed_out=%s;killed=%s;skipped=%s;rejected=%s\n"
                            % (to_text(item.get("command")),
                               to_text(item.get("cwd")),
                               to_text(item.get("output")).rstrip(),
                               code if code is not None else "none",
                               bool(item.get("timedOut")),
                               bool(item.get("killed")),
                               bool(item.get("skipped")),
                               bool(item.get("rejected"))))
        ok = all(item.get("exitCode") == 0 and not item.get("timedOut")
                 and not item.get("killed") and not item.get("skipped")
                 and not item.get("rejected") for item in records)
        body = u"\n".join(sections) + u"exit_code=%d\n" % (0 if ok else 1)
    try:
        _write_text(path, body)
    except Exception:
        return None
    return path


# ── 命令分组 / 合并 / 过滤 ──────────────────────────────────────────────────

# **构建系统** —— 同一个系统的命令**串行**跑（共享 ``target/``、``~/.m2``）。
BUILD_SYSTEMS = {
    "mvn": "maven", "mvn.cmd": "maven", "mvnw": "maven", "mvnw.cmd": "maven",
    "gradlew": "gradle", "gradlew.bat": "gradle", "gradle": "gradle",
    "npm": "node", "npx": "node", "yarn": "node", "pnpm": "node",
    "pytest": "pytest", "python": "pytest", "python3": "pytest", "py": "pytest",
}


def _is_pytest_command(command):
    argv = cmdutil.split_command(command or "")
    if not argv:
        return False
    head = os.path.basename(argv[0]).lower()
    if head in ("pytest", "py.test"):
        return True
    return head in ("python", "python3", "py") and "pytest" in argv[1:]


def _command_has_junit_report(command):
    """命令参数是否显式配置了文件型 JUnit 报告。"""
    argv = cmdutil.split_command(command or "")
    for index, token in enumerate(argv):
        lower = token.lower()
        if (lower in ("--junitxml", "--junit-xml")
                or lower.startswith("--junitxml=")
                or lower.startswith("--junit-xml=")
                or "jest-junit" in lower):
            return True
        if lower in ("--reporter", "--reporters", "--test-reporter"):
            value = argv[index + 1].lower() if index + 1 < len(argv) else ""
            if "junit" in value:
                return True
        if (lower.startswith("--reporter=") or lower.startswith("--reporters=")
                or lower.startswith("--test-reporter=")) and "junit" in lower:
            return True
        if lower in ("--reporter-options", "--reporter-option"):
            value = argv[index + 1].lower() if index + 1 < len(argv) else ""
            if "mochafile" in value:
                return True
        if (lower.startswith("--reporter-options=")
                or lower.startswith("--reporter-option=")) and "mochafile" in lower:
            return True
    return False


def _config_texts(repo_root, names):
    """有界读取仓库内构建/测试配置，避免每个命令反复全仓扫描。"""
    if not repo_root or not os.path.isdir(repo_root):
        return
    wanted = set(name.lower() for name in names)
    count = 0
    total = 0
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = [name for name in dirs
                   if name not in SKIP_DIRS and name not in ("target", "build", "dist", "out")]
        for name in files:
            if name.lower() not in wanted:
                continue
            count += 1
            if count > 200:
                return
            path = os.path.join(root, name)
            try:
                if os.path.getsize(path) > 512 * 1024:
                    continue
                handle = io.open(path, encoding="utf-8", errors="replace")
                try:
                    text = handle.read()
                finally:
                    handle.close()
            except Exception:
                continue
            total += len(text)
            if total > 4 * 1024 * 1024:
                return
            yield path, text


def _pytest_junit_configured(repo_root):
    """pytest 的 addopts/命令行是否启用 ``--junitxml``。"""
    names = ("pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini")
    for _path, text in _config_texts(repo_root, names):
        if re.search(r"--junit(?:xml|-xml)(?:[=\s]|$)", text, re.I):
            return True
    return False


def _node_junit_configured(repo_root):
    """Node 测试脚本/Jest/Vitest/Mocha 是否配置文件型 JUnit 报告。"""
    if any(os.environ.get(name) for name in (
            "JEST_JUNIT_OUTPUT_DIR", "JEST_JUNIT_OUTPUT_NAME",
            "JEST_JUNIT_PATH", "JEST_JUNIT_FILE_NAME")):
        return True
    for path, text in _config_texts(repo_root, ("package.json",)):
        try:
            payload = json.loads(text)
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        scripts = payload.get("scripts")
        if isinstance(scripts, dict) and any(
                _command_has_junit_report(to_text(value)) for value in scripts.values()):
            return True
        jest = payload.get("jest")
        if isinstance(jest, dict):
            reporters = jest.get("reporters")
            if isinstance(reporters, list) and any(
                    "junit" in to_text(item).lower() for item in reporters):
                return True
        reporters = payload.get("reporters")
        if isinstance(reporters, list) and any(
                "junit" in to_text(item).lower() for item in reporters):
            return True
    config_names = ("jest.config.js", "jest.config.ts", "jest.config.mjs",
                    "jest.config.cjs", "jest.config.json", "vitest.config.js",
                    "vitest.config.ts", "vite.config.js", "vite.config.ts",
                    "playwright.config.js", "playwright.config.ts",
                    ".mocharc.js", ".mocharc.json", ".mocharc.yml", ".mocharc.yaml")
    for _path, text in _config_texts(repo_root, config_names):
        if "jest-junit" in text.lower():
            return True
        if re.search(r"(?:reporter|reporters)[^\n]{0,200}\bjunit\b", text, re.I):
            return True
        if re.search(r"[\"']junit[\"'][\s\S]{0,200}(?:reporter|reporters)", text, re.I):
            return True
    return False


def _command_report_paths(repo_root, command):
    """从显式报告参数中提取仓库内的报告文件路径。"""
    paths = []

    def add(value):
        if not isinstance(value, str) or not value.strip():
            return
        absolute = os.path.abspath(os.path.join(repo_root, value.strip()))
        try:
            relative = os.path.relpath(absolute, repo_root)
        except Exception:
            return
        if relative == ".." or relative.startswith(".." + os.sep):
            return
        if absolute not in paths:
            paths.append(absolute)

    def add_reporter_options(value):
        # Mocha：``--reporter-options mochaFile=./report.xml,toConsole=true``
        # 报告路径藏在选项串里，不解析就等于「没配置报告」。
        for item in to_text(value).split(","):
            key, sep, path = item.partition("=")
            if sep and key.strip().lower() in ("output", "mochafile"):
                add(path)

    argv = cmdutil.split_command(command or "")
    index = 0
    while index < len(argv):
        token = argv[index]
        lower = token.lower()
        option = None
        value = None
        for flag in ("--junitxml", "--junit-xml", "--outputfile",
                     "--output-file", "--test-reporter-destination"):
            if lower == flag and index + 1 < len(argv):
                option = flag
                value = argv[index + 1]
                index += 1
                break
            if lower.startswith(flag + "="):
                option = flag
                value = token.split("=", 1)[1]
                break
        if option:
            add(value)
        elif lower in ("--reporter-options", "--reporter-option") \
                and index + 1 < len(argv):
            add_reporter_options(argv[index + 1])
            index += 1
        elif lower.startswith("--reporter-options=") \
                or lower.startswith("--reporter-option="):
            add_reporter_options(token.split("=", 1)[1])
        index += 1
    return paths


def _configured_report_paths(repo_root, command, spec=None):
    """命令/scope 显式配置的 JUnit 文件路径，用于突破默认 report glob。"""
    spec = spec if isinstance(spec, dict) else {}
    paths = _command_report_paths(repo_root, command)
    for key in ("junitReport", "junitXml", "reportPath"):
        value = spec.get(key)
        if isinstance(value, str):
            candidate = _command_report_paths(repo_root, "--junitxml=" + value)
            paths.extend(item for item in candidate if item not in paths)
        elif isinstance(value, list):
            for item in value:
                candidate = _command_report_paths(repo_root, "--junitxml=" + to_text(item))
                paths.extend(path for path in candidate if path not in paths)
    report = spec.get("report")
    if isinstance(report, dict):
        for key in ("path", "file", "outputFile"):
            candidate = _command_report_paths(
                repo_root, "--junitxml=" + to_text(report.get(key) or ""))
            paths.extend(item for item in candidate if item not in paths)
    output_dir = os.environ.get("JEST_JUNIT_OUTPUT_DIR") or ""
    output_name = (os.environ.get("JEST_JUNIT_OUTPUT_NAME")
                   or os.environ.get("JEST_JUNIT_FILE_NAME") or "junit.xml")
    if output_dir:
        candidate = _command_report_paths(repo_root, os.path.join(output_dir, output_name))
        paths.extend(item for item in candidate if item not in paths)
    direct = os.environ.get("JEST_JUNIT_PATH") or ""
    if direct:
        candidate = _command_report_paths(repo_root, direct)
        paths.extend(item for item in candidate if item not in paths)
    if build_system_of(command) == "node":
        # npm/yarn 脚本里的 JUnit 输出参数不会出现在 npm 命令本身。
        for _path, text in _config_texts(repo_root, ("package.json",)):
            try:
                payload = json.loads(text)
            except Exception:
                continue
            scripts = payload.get("scripts") if isinstance(payload, dict) else None
            if not isinstance(scripts, dict):
                continue
            for script in scripts.values():
                if not _command_has_junit_report(to_text(script)):
                    continue
                for item in _command_report_paths(repo_root, to_text(script)):
                    if item not in paths:
                        paths.append(item)
    return paths


def junit_report_configured(repo_root, command, spec=None):
    """这条命令是否应产出可收编的 JUnit XML。

    Maven Surefire / Gradle Test 默认产出 JUnit XML；pytest/Node 等只有显式
    配置了文件型报告才强制要报告。没有配置的成功命令标「计数不可核对」，
    不能误判成零用例。
    """
    spec = spec if isinstance(spec, dict) else {}
    if spec.get("reportConfigured") is True:
        return True
    if any(to_text(spec.get(key) or "").strip()
           for key in ("junitReport", "junitXml", "reportPath")):
        return True
    report = spec.get("report")
    if isinstance(report, dict) and to_text(report.get("type") or "").lower() == "junit":
        return True
    if _command_has_junit_report(command):
        return True
    system = build_system_of(command)
    if system in ("maven", "gradle"):
        return True
    if _is_pytest_command(command):
        return _pytest_junit_configured(repo_root)
    if system == "node":
        return _node_junit_configured(repo_root)
    return False


# **surefire 兜底参数** —— ``-Dtest=`` 过滤会被套到 ``-am`` 带进来的依赖模块上，
# 依赖模块没有匹配的测试类时 surefire 直接失败（"No tests matching pattern"）。
SUREFIRE_FLAGS = ("-Dsurefire.failIfNoSpecifiedTests=false",
                   "-DfailIfNoTests=false")


def build_system_of(command):
    """这条命令属于哪个构建系统。"""
    argv = cmdutil.split_command(command)
    if not argv:
        return u"?"
    head = os.path.basename(argv[0]).lower()
    return BUILD_SYSTEMS.get(head, head)


def _unique(items):
    """去重（保序）。"""
    seen = []
    for item in items or []:
        if item and item not in seen:
            seen.append(item)
    return seen


def _maven_shape(argv):
    """mvn 命令 → ``(去掉 -pl 取值与 -Dtest 的参数列表, 模块, 测试类)``。"""
    modules = []
    tests = []
    pl_index = -1
    test_index = -1
    for index, token in enumerate(argv):
        if token == "-pl" and index + 1 < len(argv):
            pl_index = index
            modules = [item for item in argv[index + 1].split(",") if item]
        elif token.startswith("-Dtest="):
            test_index = index
            tests = [item for item in token[len("-Dtest="):].split(",") if item]
    shape = []
    for index, token in enumerate(argv):
        if pl_index >= 0 and index == pl_index + 1:
            continue
        if test_index >= 0 and index == test_index:
            continue
        shape.append(token)
    return shape, modules, tests


def merge_maven_commands_with_map(commands):
    """多条同形状 Maven 命令 → ``(合并命令, 原始模块→选择器映射)``。

    合并命令仍用 ``-pl`` / ``-Dtest`` 并集执行，但**对账不能用这个并集**：
    ``app:ATest`` 与 ``other:BTest`` 合并后，必须分别拿 app / other 的报告
    核对原选择器，否则 app 的 ATest 报告可能把 other 的漏跑盖掉。
    """
    if len(commands) < 2:
        return None, []
    parsed = []
    for command in commands:
        argv = cmdutil.split_command(command)
        shape, modules, tests = _maven_shape(argv)
        parsed.append({"argv": argv, "shape": shape,
                       "modules": modules, "tests": tests})
    # 过滤/模块选择的有无与多副本会改变 Maven 语义，不能靠合并后的并集猜。
    test_counts = [sum(1 for token in item["argv"] if token.startswith("-Dtest"))
                   for item in parsed]
    project_counts = [sum(1 for token in item["argv"] if token == "-pl")
                      for item in parsed]
    if (len(set(test_counts)) != 1 or len(set(project_counts)) != 1
            or any(count > 1 for count in test_counts + project_counts)):
        return None, []
    shapes = set(tuple(item["shape"]) for item in parsed)
    if len(shapes) != 1:
        return None, []
    base_argv = parsed[0]["argv"]
    modules = _unique([module for item in parsed for module in item["modules"]])
    tests = _unique([name for item in parsed for name in item["tests"]])
    merged = []
    index = 0
    while index < len(base_argv):
        token = base_argv[index]
        if token == "-pl" and index + 1 < len(base_argv):
            merged.append(u"-pl")
            merged.append(u",".join(modules))
            index += 2
            continue
        if token.startswith("-Dtest="):
            merged.append(u"-Dtest=" + u",".join(tests))
            index += 1
            continue
        merged.append(token)
        index += 1
    mapping = [{"command": commands[position],
                "modules": list(item["modules"]),
                "selectors": list(item["tests"])}
               for position, item in enumerate(parsed) if item["tests"]]
    return u" ".join(merged), mapping


def merge_maven_commands(commands):
    """多条形状相同的 maven 命令 → **一条**（保留旧调用契约）。

    每个模块一条 ``mvn -pl X -am test`` 时，**依赖模块（``-am`` 带进来的）
    会被重复编译、重复跑测试**。形状不同就不合；带 ``-Dtest`` 的调用方应
    使用 :func:`merge_maven_commands_with_map` 保留逐模块选择器映射。
    """
    merged, _mapping = merge_maven_commands_with_map(commands)
    return merged


def harden_test_filter(command):
    """给带 ``-Dtest=`` 的 maven 命令补上 surefire 兜底参数。

    **为什么**：``-pl X -am test -Dtest=A`` 会把过滤器套到 ``-am`` 带进来的
    依赖模块上，依赖模块没有 A 这个测试类时 surefire **直接失败**
    （"No tests matching pattern"）—— 明明要测的模块没问题，却被依赖模块判死。
    """
    if build_system_of(command) != "maven":
        return command
    argv = cmdutil.split_command(command)
    if not any(token.startswith("-Dtest=") for token in argv):
        return command
    for flag in SUREFIRE_FLAGS:
        if flag not in argv:
            argv.append(flag)
    return u" ".join(argv)


def group_commands(commands):
    """命令 → 按「构建系统」分组（**组内串行，组间并行**）。

    ## 为什么不能一股脑并行

    多条 maven 命令同时跑，会**同时编译同一批依赖模块**（``-am`` 带进来的）——
    同一个 ``target/`` 被两个进程同时写，互相踩；``~/.m2`` 也会抢。
    所以：**同一构建系统的命令串行**，只有不同系统（后端 maven / 前端 npm）
    才并行。
    """
    groups = []
    index = {}
    for command in commands:
        key = build_system_of(command)
        if key not in index:
            index[key] = len(groups)
            groups.append({"system": key, "commands": []})
        groups[index[key]]["commands"].append(command)
    return groups


def _log_path(feature_dir, phase, index, command, prefix=""):
    """每条命令的完整输出落盘路径。"""
    if not feature_dir:
        return None
    argv = cmdutil.split_command(command)
    head = os.path.basename(argv[0]).lower() if argv else u"cmd"
    head = u"".join([char if char.isalnum() or char in "-_" else "-"
                     for char in head]) or u"cmd"
    directory = os.path.join(feature_dir, "review", "logs")
    try:
        if not os.path.isdir(directory):
            os.makedirs(directory)
    except Exception:
        return None
    parts = [phase]
    if prefix:
        parts.append(u"".join(char if char.isalnum() or char in "-_" else "-"
                              for char in prefix))
    parts.extend(["%02d" % index, head])
    return os.path.join(directory, u"%s.log" % u"-".join(parts))


# ── 只重跑失败用例 ─────────────────────────────────────────────────────────


def failed_test_classes(feature_dir):
    """上一轮**失败**的测试类 → ``[类名, …]``（从已收编的 JUnit 里取）。

    **用途**：修完一个 bug 之后不用整轮重跑 —— 只跑上次挂的那几条。
    """
    path = os.path.join(evidence_dir(feature_dir), "unit-test.junit.xml")
    if not os.path.isfile(path) or ElementTree is None:
        return []
    try:
        handle = io.open(path, encoding="utf-8", errors="replace")
        try:
            text = handle.read()
        finally:
            handle.close()
        root = ElementTree.fromstring(text.encode("utf-8"))
    except Exception:
        return []
    names = []
    for case in root.iter():
        tag = (case.tag or "").split("}")[-1]
        if tag != "testcase":
            continue
        failed = False
        for child in case:
            child_tag = (child.tag or "").split("}")[-1]
            if child_tag in ("failure", "error"):
                failed = True
                break
        if not failed:
            continue
        classname = case.get("classname") or ""
        simple = classname.rsplit(".", 1)[-1] if classname else ""
        if not simple:
            name = case.get("name") or ""
            simple = name.split("#")[0]
        if simple:
            names.append(simple)
    return _unique(names)


def apply_only_failed(specs, classes):
    """只重跑失败用例 → 给 maven 命令套上 ``-Dtest=<失败类>``。

    **非 maven 命令原样保留** —— 没法用 ``-Dtest`` 表达，就照常跑。
    """
    if not classes:
        return specs, []
    updated = []
    applied = []
    for spec in specs:
        command = spec.get("command") or u""
        if build_system_of(command) != "maven":
            updated.append(spec)
            continue
        argv = cmdutil.split_command(command)
        if not any(token.startswith("-Dtest=") for token in argv):
            updated.append(spec)
            continue
        new_argv = []
        for token in argv:
            if token.startswith("-Dtest="):
                new_argv.append(u"-Dtest=" + u",".join(_unique(classes)))
            else:
                new_argv.append(token)
        updated.append(dict(spec, command=u" ".join(new_argv)))
        applied.append(u" ".join(new_argv))
    return updated, applied


# ── 跑 ────────────────────────────────────────────────────────────────────


def build_commands_from_targets(targets):
    """从 ``test-targets.json`` 里取编译命令（没有就返回空列表）。

    支持的写法（**从外到内**，同层内 ``build`` 先于 ``buildCommands``）：

    1. 顶层 ``buildCommands``（字符串数组）；
    2. ``backend.build`` / ``frontend.build``（单条命令字符串）；
    3. ``backend.buildCommands`` / ``frontend.buildCommands``（字符串数组）。

    第 3 种是**踩过的坑**：写进 ``backend{}`` 里却写成 ``buildCommands``
    → 插件只认单条 ``build`` → 连续两次报「没有编译命令」。
    """
    commands = []
    if not isinstance(targets, dict):
        return commands
    raw = targets.get("buildCommands")
    if isinstance(raw, list):
        for item in raw:
            text = to_text(item).strip()
            if text:
                commands.append(text)
    for key in ("backend", "frontend"):
        part = targets.get(key)
        if not isinstance(part, dict):
            continue
        text = to_text(part.get("build") or "").strip()
        if text and text not in commands:
            commands.append(text)
        nested = part.get("buildCommands")
        if isinstance(nested, list):
            for item in nested:
                text = to_text(item).strip()
                if text and text not in commands:
                    commands.append(text)
        elif isinstance(nested, str):
            text = nested.strip()
            if text and text not in commands:
                commands.append(text)
    return commands


def test_commands_from_scope(scope):
    """从 ``test-scope.json`` 里取建议的测试命令。"""
    commands = []
    if not isinstance(scope, dict):
        return commands
    for key in ("backend", "frontend"):
        part = scope.get(key)
        if not isinstance(part, dict):
            continue
        for item in part.get("commands") or []:
            text = to_text(item).strip()
            if text and text not in commands:
                commands.append(text)
    return commands


def test_command_specs(scope):
    """从 ``test-scope.json`` 里取测试命令 **+ 每条自己的超时**。

    命令可以写成两种样子：

    - ``"mvn -q -pl a -am test"`` —— 普通字符串（超时用全局默认）；
    - ``{"command": "mvn -q -pl a -am test", "timeout": 900}`` ——
      **给这条命令单独定超时**。

    ## 为什么要按条定超时

    全局默认是 1800 秒（30 分钟），但「后端单测」和「前端 e2e」的合理耗时
    差一个量级。**一条命令卡住就白等 30 分钟** —— 串行跑两条就是 1 小时。
    按条定超时，把「等多久算卡住」交给写 ``test-scope.json`` 的人。
    """
    specs = []
    if not isinstance(scope, dict):
        return specs
    for key in ("backend", "frontend"):
        part = scope.get(key)
        if not isinstance(part, dict):
            continue
        for item in part.get("commands") or []:
            spec = _command_spec(item)
            if not spec:
                continue
            if not any(existing["command"] == spec["command"]
                       for existing in specs):
                specs.append(spec)
    return specs


def _command_spec(item):
    """一条命令 → ``{"command": ..., "timeout": None|int}``。"""
    if isinstance(item, dict):
        command = to_text(item.get("command") or "").strip()
        timeout = item.get("timeout")
        try:
            timeout = int(timeout) if timeout is not None else None
        except Exception:
            timeout = None
        if not command:
            return None
        result = {"command": command, "timeout": timeout}
        cwd = item.get("cwd")
        if isinstance(cwd, str) and cwd.strip():
            result["cwd"] = cwd.strip()
        for key in ("junitReport", "junitXml", "reportPath", "reportConfigured", "report"):
            if key in item:
                result[key] = item[key]
        return result
    text = to_text(item).strip()
    if not text:
        return None
    return {"command": text, "timeout": None}


def run_command(command, cwd="", timeout=TEST_TIMEOUT, log_path=None):
    """跑一条命令 → 记录（``{"command", "exitCode", "timedOut", "output"}``）。

    **完整输出落盘**（``log_path``）—— 记录里只留尾巴（终端好看），
    完整内容留在 ``review/logs/`` 里：测试挂了**不用重跑**就能看堆栈。
    """
    argv = cmdutil.split_command(command)
    started = time.time()
    run = cmdutil.run_argv(argv, cwd, timeout, full=True)
    ended = time.time()
    output = run.get("output") or u""
    record = {
        "command": to_text(command),
        "cwd": to_text(cwd),
        "exitCode": run.get("exitCode"),
        "timedOut": bool(run.get("timedOut")),
        # **被终止 ≠ 测试失败** —— 超时是我们自己杀的命令，
        # 报告里要说清「被终止」，不能记成「有测试挂了」。
        "terminated": run.get("terminated") or "",
        "killed": bool(run.get("killed")),
        "output": cmdutil.tail(output, 2000),
        "outputBytes": run.get("outputBytes") or 0,
        # **耗时** —— 没有它就只能看到「跑了很久」，看不到「多久」。
        "durationSeconds": round(ended - started, 1),
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(started)),
        "endedAt": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ended)),
        "logPath": None,
    }
    if log_path:
        header = (u"$ %s\n# 目录：%s\n# 开始：%s\n# 结束：%s\n# 退出码：%s\n"
                  u"# 超时：%s\n\n"
                  % (to_text(command), to_text(cwd), record["startedAt"],
                     record["endedAt"], record["exitCode"], record["timedOut"]))
        try:
            _write_text(log_path, header + output)
            record["logPath"] = log_path
        except Exception:
            record["logPath"] = None
    return record


def _rejected_record(spec, repo_root, operators):
    """命令里有 shell 操作符 → **不跑**，把原因说清楚。

    插件不经 shell 执行（避免 ``;`` ``&&`` 重定向被放开），这些符号会被
    当成**普通参数**传给程序 —— 命令必然跑挂，而且报错很难指向真因。
    """
    return {
        "command": spec.get("command") or u"",
        "cwd": to_text(repo_root),
        "exitCode": None,
        "timedOut": False,
        "rejected": True,
        "output": (u"命令里有 %s —— 插件**不经 shell 执行**（避免重定向与分隔符"
                   u"被放开），这些符号会被当成普通参数传给程序，命令必然跑挂。"
                   u"请改成**单条命令**；要串多条就拆成两条，分别写在 "
                   u"test-scope.json 的 commands 里。"
                   % u"、".join(operators)),
        "durationSeconds": 0.0,
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "endedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "logPath": None,
        "reportFiles": [],
    }


def _run_specs(specs, repo_root, timeout, budget_seconds=None, parallel=True,
                phase="test", feature_dir="", log_prefix=""):
    """跑一组命令 → 记录列表（**组间并行、同一构建系统内部串行**）。

    ## 为什么要分组

    早先是**一股脑并行**：后端 30 分钟 + 前端 30 分钟 = 1 小时，
    而且后面的命令要等前面的跑完才开始 —— 两条互不依赖的命令
    串着跑纯属白等。

    但**同一构建系统的命令不能并行** —— 多条 maven 命令同时跑，
    会**同时编译同一批依赖模块**（``-am`` 带进来的），同一个 ``target/``
    被两个进程同时写、``~/.m2`` 也会抢。所以：**组间并行、组内串行**。

    ## 节点级预算（``budget_seconds``）

    这一轮最多花多久。超了就不再起新的命令，**已跑完的照常收证据**，
    没跑的如实记「未执行（超出预算）」—— 而不是继续等到天荒地尽。

    每条命令实际拿到的超时 = ``min(这条自己的超时, 剩余预算)``。
    """
    records = []
    if not specs:
        return records
    started = time.time()
    budget_deadline = None
    if budget_seconds:
        budget_deadline = started + float(budget_seconds)

    def _effective_timeout(spec):
        limit = spec.get("timeout") or timeout
        if budget_deadline is not None:
            remaining = budget_deadline - time.time()
            # **剩不到 1 秒就别开了** —— 起一条注定超时的命令没有意义，
            # 还会在日志里留下「超时」这种看着像失败的记录。
            if remaining <= 1:
                return None
            limit = min(limit, remaining)
        return limit

    counter = {"index": 0}
    lock = threading.Lock()

    def _next_index():
        with lock:
            value = counter["index"]
            counter["index"] += 1
            return value

    # **报告快照复用** —— 同一组（同构建系统）里的命令是**串行**跑的，
    # 上一条命令的 after 快照就是下一条命令的 before 快照。
    # 原来每条命令前后各走一遍全仓（N 条命令 = 2N 次遍历），
    # 现在每条命令只走一遍（N + 1 次）。
    #
    # **语义不变** —— before/after 差集仍然只算「本条命令产出的报告」：
    # 上一条命令的报告已经在 before 里，不会被算到本条头上。
    snapshot_cache = {}      # cwd -> {"walk": {...}, "epoch": int}
    cwd_epoch = {}          # cwd -> 该 cwd 上跑过几条命令
    snapshot_lock = threading.Lock()

    def _next_cwd_epoch(command_cwd):
        """这个 cwd 上第几条命令要跑了（从 1 开始）。"""
        with snapshot_lock:
            value = cwd_epoch.get(command_cwd, 0) + 1
            cwd_epoch[command_cwd] = value
            return value

    def _walk_snapshot(command_cwd, epoch, fresh=False):
        """走查快照 —— 上一条命令刚走过就复用它的结果。

        ``fresh=True`` 是**强制重走**（命令跑完后的 after 快照必须是新的 ——
        复用 before 那份会让差集永远为空，等于「这条命令没产出报告」）。
        """
        with snapshot_lock:
            entry = snapshot_cache.get(command_cwd)
        if not fresh and entry is not None and entry.get("epoch") == epoch - 1:
            return entry.get("walk") or {}
        walk = dict(_walk_report_files_with_mtime(command_cwd))
        with snapshot_lock:
            snapshot_cache[command_cwd] = {"walk": walk, "epoch": epoch}
        return walk

    def _run_one(spec):
        command = spec.get("command") or u""
        operators = cmdutil.shell_operators(command)
        if operators:
            return _rejected_record(spec, repo_root, operators)
        limit = _effective_timeout(spec)
        if limit is None:
            return {
                "command": command,
                "cwd": to_text(repo_root),
                "exitCode": None,
                "timedOut": False,
                "skipped": True,
                "output": u"超出本轮时间预算，没有执行。",
                "durationSeconds": 0.0,
                "logPath": None,
                "reportFiles": [],
            }
        index = _next_index()
        command_cwd = spec.get("cwd") or repo_root
        extra_reports = (_configured_report_paths(command_cwd, command, spec)
                         if phase == "test" else [])
        epoch = _next_cwd_epoch(command_cwd)
        before = (_snapshot_with(fallback=_walk_snapshot(command_cwd, epoch),
                                 repo_root=command_cwd,
                                 extra_paths=extra_reports)
                  if phase == "test" else {})
        command_started = time.time()
        record = run_command(command, command_cwd, limit,
                             log_path=_log_path(feature_dir, phase, index, command,
                                                prefix=log_prefix))
        if spec.get("mavenTestMap"):
            # 合并命令的执行参数是并集，但证据对账必须保留合并前的逐模块映射。
            record["mavenTestMap"] = list(spec.get("mavenTestMap") or [])
        if phase == "test":
            record["reportConfigured"] = junit_report_configured(
                command_cwd, command, spec)
            after = _snapshot_with(
                fallback=_walk_snapshot(command_cwd, epoch, fresh=True),
                repo_root=command_cwd, extra_paths=extra_reports)
            record["reportFiles"] = [
                os.path.join(command_cwd, relative.replace("/", os.sep))
                for relative, mtime in after.items()
                if relative not in before
                or (mtime != before[relative] and mtime >= command_started - 1)
            ]
        return record

    results = {}
    # **按构建系统分组** —— 同组（同一 target/ 与本地仓库）串行，组间并行。
    plan = []
    for group in group_commands([spec.get("command") or u"" for spec in specs]):
        plan.append([spec for spec in specs
                     if build_system_of(spec.get("command") or u"")
                     == group["system"]])

    def _run_safely(spec):
        try:
            return _run_one(spec)
        except Exception as error:
            return {
                "command": spec.get("command") or u"",
                "cwd": to_text(spec.get("cwd") or repo_root),
                "exitCode": None,
                "timedOut": False,
                "killed": True,
                "rejected": False,
                "skipped": False,
                "output": u"命令执行异常：%s" % error,
                "durationSeconds": 0.0,
                "logPath": None,
                "reportFiles": [],
            }

    def _run_plan(items):
        for spec in items:
            results[id(spec)] = _run_safely(spec)

    try:
        if not parallel:
            for items in plan:
                _run_plan(items)
        else:
            threads = []

            def _target(items):
                _run_plan(items)

            for items in plan:
                thread = threading.Thread(target=_target, args=(items,))
                thread.daemon = True
                threads.append(thread)
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
    except Exception:
        # 只补跑缺失命令，不重跑已经成功或已失败的命令。
        for spec in specs:
            if id(spec) not in results:
                results[id(spec)] = _run_safely(spec)

    records = [results[id(spec)] for spec in specs if id(spec) in results]
    return records


def run_tests(feature_dir, repo_root="", commands=None, timeout=TEST_TIMEOUT,
              write_evidence=True, budget_seconds=None, only_failed=False,
              keep_orphans=False, evidence_name="unit-test", log_prefix=""):
    """跑测试命令并收产物 → 结果字典。

    返回::

        {"commands": [...], "counts": {...} 或 None,
         "reportFiles": [...], "written": [...], "stale": [...],
         "reportNotConfiguredCommands": [...], "countsNotVerifiableCommands": [...]}

    ``commands`` 里的每一项可以是字符串，也可以是
    ``{"command": "...", "timeout": 900}``（给这条命令单独定超时）。

    ``only_failed=True`` → **只重跑上一轮失败的那几条**（修完 bug 不用整轮重跑）。

    ``evidence_name`` —— 证据落盘文件名；**并发跑多个单测节点时每个节点要一个
    自己的名字**，否则两个进程会互相抹掉对方的 ``unit-test.json``。
    """
    scope = _read_json(os.path.join(feature_dir, "review", "test-scope.json")) or {}
    specs = []
    for item in (commands or []):
        spec = _command_spec(item)
        if spec:
            specs.append(spec)
    if not specs:
        specs = test_command_specs(scope)
    if not specs:
        return {"commands": [], "counts": None, "reportFiles": [],
                "written": [], "stale": [], "reason": "没有可执行的测试命令"}

    # ── 只重跑失败用例 ────────────────────────────────────────────────
    only_failed_note = None
    if only_failed:
        classes = failed_test_classes(feature_dir)
        if classes:
            specs, _applied = apply_only_failed(specs, classes)
            only_failed_note = u"只重跑上次失败的 %d 个测试类：%s" % (
                len(classes), u"、".join(classes))
        else:
            only_failed_note = u"没有可用的失败用例记录（上次没收到测试报告）—— 按原命令跑"

    # ── 合并同形状的 maven 命令（依赖模块只编一次、只测一次）────────────
    merged_note = None
    groups = group_commands([spec.get("command") or u"" for spec in specs])
    rebuilt = []
    for group in groups:
        items = [spec for spec in specs
                 if build_system_of(spec.get("command") or u"")
                 == group["system"]]
        if group["system"] == "maven" and len(items) > 1:
            merged, test_map = merge_maven_commands_with_map(
                [item.get("command") or u"" for item in items])
            if merged:
                timeouts = [item.get("timeout") for item in items
                            if item.get("timeout")]
                rebuilt.append({"command": merged,
                                "timeout": min(timeouts) if timeouts else None,
                                "mavenTestMap": test_map})
                merged_note = (u"同一批 maven 命令合并成一条（公共依赖模块只编一次、"
                               u"只测一次）：`%s`；逐模块 -Dtest 映射已保留用于对账"
                               % merged)
                continue
        rebuilt.extend(items)
    # **surefire 兜底** —— -Dtest= 过滤套到依赖模块上会把构建判死。
    specs = [dict(spec, command=harden_test_filter(spec.get("command") or u""))
             for spec in rebuilt]

    started = time.time()
    records = _run_specs(specs, repo_root, timeout, budget_seconds,
                         phase="test", feature_dir=feature_dir,
                         log_prefix=log_prefix)

    report_files, stale = (collect_report_files_split(repo_root, started)
                           if repo_root else ([], []))
    # 单条命令的快照是权威归属；全局 mtime 扫描作为兼容兜底。
    for record in records:
        for path in record.get("reportFiles") or []:
            if path not in report_files:
                report_files.append(path)
    counts = None
    written = []
    # **孤儿报告不收编** —— 源码已经不在了（旧报告 / 临时探针），
    # 收进来会把计数搞成假绿（总结写「1 通过」，产物是「30 通过」）。
    # ``keep_orphans=True`` → **逃生门**（测试类由代码生成 / 来自依赖模块时用）。
    if keep_orphans:
        kept, orphans, orphan_note = list(report_files), [], u"按要求保留了全部报告"
    else:
        kept, orphans, orphan_note = split_orphan_reports(repo_root, report_files)
    ignored = []
    for item in orphans:
        ignored.append({
            "file": item["file"],
            "classes": item.get("classes") or [],
            "reason": item.get("reason") or u"",
        })
    if kept:
        counts = counts_from_junit(kept)
    successful = [item for item in records
                  if item.get("exitCode") == 0 and not item.get("timedOut")
                  and not item.get("killed") and not item.get("skipped")
                  and not item.get("rejected")]

    spec_by_command = dict((spec.get("command") or u"", spec) for spec in specs)

    def _report_required(record):
        if "reportConfigured" in record:
            return bool(record.get("reportConfigured"))
        command = record.get("command") or u""
        return junit_report_configured(repo_root, command, spec_by_command.get(command))

    def _reports_for(record):
        if "reportFiles" in record:
            selected = set(os.path.normcase(os.path.abspath(path))
                           for path in record.get("reportFiles") or [])
            return [path for path in kept
                    if os.path.normcase(os.path.abspath(path)) in selected]
        known, modules = _maven_command_modules(repo_root, record.get("command") or "")
        if known:
            return [path for path in kept if _report_module(repo_root, path) in modules]
        if build_system_of(record.get("command") or u"") in ("maven", "gradle"):
            # JVM 报告归属边界不明时不借别的模块报告凑数。
            return []
        # 非 JVM 命令只有一条成功命令时才能用本轮报告兜底；多条不能串。
        return list(kept) if len(successful) == 1 else []

    def _count_state(paths):
        text = merge_junit(paths)
        if not text:
            return None, "invalid"
        counts = review_evidence_parse(text)
        if not counts or not counts.get("total"):
            return None, "zero"
        return counts, "counted"

    zero_case_commands = []
    no_report_commands = []
    report_not_configured_commands = []
    counts_not_verifiable_commands = []
    invalid_report_commands = []
    command_reports = {}
    selector_reports = {}

    def _assess(command, relevant, required):
        """核对一条原始命令的报告 → counted/zero/not-configured/invalid。"""
        if not relevant:
            if required:
                no_report_commands.append(command)
                zero_case_commands.append(command)
                return "zero"
            report_not_configured_commands.append(command)
            counts_not_verifiable_commands.append(command)
            return "not-configured"
        _command_counts, state = _count_state(relevant)
        if state == "counted":
            return state
        if state == "zero":
            zero_case_commands.append(command)
            return state
        invalid_report_commands.append(command)
        counts_not_verifiable_commands.append(command)
        return state

    for record in successful:
        command = record.get("command") or u""
        relevant = _reports_for(record)
        command_reports[id(record)] = relevant
        required = _report_required(record)
        record["reportConfigured"] = required
        mapping = record.get("mavenTestMap") or []
        if mapping:
            # 合并后的 -Dtest 并集只用于执行；零报告/零用例/静默跳过都必须
            # 回到合并前的「原始模块 → 选择器」逐条对账。
            states = []
            for entry in mapping:
                original = entry.get("command") or command
                known, modules = _maven_command_modules(repo_root, original)
                if known:
                    entry_reports = [path for path in relevant
                                     if _report_module(repo_root, path) in modules]
                elif not relevant:
                    # 本次命令根本没有新报告，无需模块边界也能确认零报告。
                    entry_reports = []
                else:
                    entry_reports = []
                    counts_not_verifiable_commands.append(original)
                    states.append("unverifiable")
                    selector_reports.setdefault(id(record), []).append((original, []))
                    continue
                selector_reports.setdefault(id(record), []).append((original, entry_reports))
                states.append(_assess(original, entry_reports,
                                      junit_report_configured(repo_root, original)))
            record["countsVerifiable"] = bool(states) and all(
                state == "counted" for state in states)
            if any(state == "zero" for state in states):
                record["zeroTests"] = True
            record["reportStatus"] = (
                "verified" if record["countsVerifiable"] else
                ("zero" if record.get("zeroTests") else "unverifiable"))
        else:
            selectors, reliable = _requested_test_selectors(command)
            known_modules, _modules = _maven_command_modules(repo_root, command)
            if relevant and reliable and selectors and not known_modules:
                # 报告确实是这条命令新写的，但无法确定它属于哪个 reactor
                # 模块；不能据此宣称 -Dtest 选择已在目标模块执行。
                counts_not_verifiable_commands.append(command)
                state = "unverifiable"
            else:
                state = _assess(command, relevant, required)
            record["countsVerifiable"] = state == "counted"
            if state == "zero":
                record["zeroTests"] = True
            record["reportStatus"] = {
                "counted": "verified", "zero": "zero",
                "not-configured": "not-configured", "invalid": "invalid",
            }.get(state, state)
    empty_test_run = bool(zero_case_commands)

    # ── 「被静默跳过的测试选择」对账 ──────────────────────────────────
    # 每条成功命令只花自己目标模块的报告；B 模块的报告不能证明 A 模块跑过。
    # 合并命令拆回原始映射，避免选择器并集跨模块互相作证。
    silent_skips = []
    silent_notes = []
    for record in successful:
        entries = selector_reports.get(id(record)) or [
            (record.get("command") or u"", command_reports.get(id(record)) or [])]
        for command, reports in entries:
            skipped, note = detect_silent_skips(repo_root, [command], reports)
            silent_skips.extend(skipped)
            if note:
                silent_notes.append(note)
    silent_skips = _unique(silent_skips)
    silent_note = u"\n".join(silent_notes)

    if write_evidence and (kept or records):
        _counts, written = write_unit_test_evidence(
            feature_dir, kept, ignored, silent_skips=silent_skips,
            silent_skip_note=silent_note, records=records,
            empty_test_run=empty_test_run, zero_case_commands=zero_case_commands,
            no_report_commands=no_report_commands,
            report_not_configured_commands=report_not_configured_commands,
            counts_not_verifiable_commands=counts_not_verifiable_commands,
            name=evidence_name)

    _record_timeline(feature_dir, records, "test")
    # **被终止的命令单列** —— 超时是我们自己杀的，**不是测试失败**。
    terminated = [item for item in records
                  if item.get("timedOut") or item.get("killed")]
    failed = [item for item in records
              if not item.get("timedOut") and not item.get("killed")
              and not item.get("skipped") and not item.get("rejected")
              and item.get("exitCode") not in (0,)]
    return {
        "commands": records,
        "counts": counts,
        "emptyTestRun": empty_test_run,
        "zeroCaseCommands": zero_case_commands,
        "noReportCommands": _unique(no_report_commands),
        "reportNotConfiguredCommands": _unique(report_not_configured_commands),
        "countsNotVerifiableCommands": _unique(counts_not_verifiable_commands),
        "invalidReportCommands": _unique(invalid_report_commands),
        "countsVerifiable": bool(counts) and not (
            report_not_configured_commands or counts_not_verifiable_commands),
        "failedCommands": [item.get("command") or u"" for item in failed],
        # **静默跳过的测试选择** —— 名字 + 说明，报告里要看得见。
        "silentSkips": silent_skips,
        "silentSkipNote": silent_note,
        "reportFiles": [os.path.relpath(item, repo_root) if repo_root else item
                        for item in report_files],
        "collectedFiles": [os.path.relpath(item, repo_root) if repo_root else item
                           for item in kept],
        "ignoredReports": ignored,
        "orphanNote": orphan_note,
        "terminated": [item.get("command") or u"" for item in terminated],
        "terminatedCount": len(terminated),
        "written": written,
        "stale": stale,
        "budgetSeconds": budget_seconds,
        "mergedCommand": merged_note,
        "onlyFailed": only_failed_note,
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S",
                                    time.localtime(started)),
    }


def _record_timeline(feature_dir, records, phase):
    """把每条命令的耗时记进账本（``review/timeline.json``）。"""
    if not feature_dir:
        return
    try:
        from . import timeline
    except Exception:
        return
    for item in records or []:
        command = item.get("command") or ""
        if not command:
            continue
        if item.get("skipped"):
            status = timeline.STATUS_SKIPPED
        elif item.get("rejected"):
            status = timeline.STATUS_SKIPPED
        elif item.get("timedOut"):
            status = timeline.STATUS_TIMEOUT
        elif item.get("zeroTests"):
            status = timeline.STATUS_FAILED
            detail = u"命令退出码 0，但本轮没有收集到任何测试用例"
        elif item.get("exitCode") == 0:
            status = timeline.STATUS_OK
        else:
            status = timeline.STATUS_FAILED
        detail = u"退出码 %s" % item.get("exitCode")
        if item.get("timedOut"):
            detail = u"超时（超过这条命令自己的上限）"
        elif item.get("skipped"):
            detail = u"超出本轮时间预算，没有执行"
        elif item.get("rejected"):
            detail = u"命令没跑：里面有 shell 操作符，插件不经 shell 执行"
        # **完整输出落在哪儿** —— 挂了不用重跑就能去看。
        if item.get("logPath"):
            detail = u"%s（完整输出：%s）" % (detail, item["logPath"])
        extra = {"logPath": item["logPath"]} if item.get("logPath") else None
        timeline.record(feature_dir, u"跑测试 · %s" % command, phase=phase,
                        status=status,
                        duration_seconds=item.get("durationSeconds") or 0.0,
                        detail=detail, extra=extra)


def run_compile(feature_dir, repo_root="", commands=None, timeout=COMPILE_TIMEOUT,
                write_evidence=True, budget_seconds=None, parallel=False,
                evidence_name="compile", log_prefix=""):
    """跑编译命令 → ``compile.txt``。

    **编译不过就如实记失败** —— 编译失败也是证据，不该被藏起来。

    默认串行；pipeline 可开启分组并行，异构建系统并行、同构建系统串行，
    避免多条 maven 抢同一个本地仓库（``~/.m2``）。
    """
    targets = _read_json(os.path.join(feature_dir, "review", "test-targets.json")) or {}
    specs = []
    for item in (commands or []):
        spec = _command_spec(item)
        if spec:
            specs.append(spec)
    if not specs:
        for text in build_commands_from_targets(targets):
            specs.append({"command": text, "timeout": None})
    if not specs:
        return {"commands": [], "path": None,
                "reason": "没有编译命令（test-targets.json 里写顶层 buildCommands，"
                          "或 backend.build / frontend.build，"
                          "或 backend.buildCommands / frontend.buildCommands）"}

    records = _run_specs(specs, repo_root, timeout, budget_seconds,
                          parallel=parallel, phase="compile",
                          feature_dir=feature_dir, log_prefix=log_prefix)

    first = records[0]
    path = None
    if write_evidence:
        path = write_compile_evidence(feature_dir, first.get("command"),
                                      first.get("exitCode"),
                                      first.get("output") or "", records=records,
                                      name=evidence_name)
    failed = [item for item in records
              if item.get("exitCode") not in (0,)
              and not item.get("timedOut") and not item.get("killed")]
    # **被终止的单独算** —— 超时不是「编译失败」。
    terminated = [item for item in records
                  if item.get("timedOut") or item.get("killed")]
    _record_timeline(feature_dir, records, "compile")
    return {
        "commands": records,
        "path": path,
        "failed": len(failed),
        "terminated": [item.get("command") or u"" for item in terminated],
        "terminatedCount": len(terminated),
        "budgetSeconds": budget_seconds,
    }


def write_run_record(feature_dir, payload, name="test-runs"):
    """把这一轮的执行记录落 ``review/evidence/<name>.json``（留痕）。

    ``name`` —— 并发跑多个单测节点时每个节点写自己的 ``test-runs-<节点>.json``，
    编排再合并回收编器认的 ``test-runs.json``；不隔离会互相覆盖。
    """
    path = os.path.join(evidence_dir(feature_dir), "%s.json" % name)
    try:
        _write_json(path, payload)
    except Exception:
        return None
    return path
