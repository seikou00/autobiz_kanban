# -*- coding: utf-8 -*-
"""**测试范围推导** —— 从代码改动算出「这次该测什么」。

**为什么要有它**：测试范围如果由 agent 临场决定，同一个改动两次跑出的
测试面可能完全不一样，报告里也就没法对账（「测了什么」说不清）。
这里把范围**确定性地算出来**：改动文件 → 所属模块 → 对应的测试文件 →
建议的测试命令，人和 agent 照着同一份范围跑。

**只认事实**：仓库里没有对应测试文件的改动，**不假装有** —— 直接列进
``untested``（本次改动没有对应测试），让报告如实写出来。

**落点**：``<FEATURE_DIR>/review/test-scope.json``（插件算、agent 读）。

**前后端两个仓库**：测试常跨前后端，所以范围按「后端」「前端」分别算，
仓库路径从 ``<FEATURE_DIR>/review/test-targets.json`` 读
（那是技能交互时问用户得到的，插件只读不猜）。

只用标准库，**要求 Python 3.7+**。
"""

import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ElementTree

# 落点文件名
SCOPE_NAME = "test-scope.json"
TARGETS_NAME = "test-targets.json"
# **环境资源探测产物** —— 就绪状态以它为准（不再看清单里的布尔）。
PROBE_NAME = "env-probe.json"

# ── 测试文件名的常见形状 ────────────────────────────────────────────────────
#
# ``Foo.java`` → ``FooTest.java`` / ``FooTests.java`` / ``FooIT.java``
_JAVA_TEST_SUFFIXES = ("Test", "Tests", "IT", "Case")
# ``foo.ts`` → ``foo.test.ts`` / ``foo.spec.ts`` / ``__tests__/foo.ts``
_JS_TEST_SUFFIXES = (".test.", ".spec.")
# Python 项目的构建/测试标记（按优先级）—— 用来认定模块根与识别技术栈。
_PYTHON_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg", "tox.ini",
                   "pytest.ini", "requirements.txt")

# **字符串类型** —— JSON 读出来的路径是 ``str``。
STRING_TYPES = (str,)

# 遍历仓库时跳过的目录（依赖、构建产物、IDE 配置）。
_SKIP_DIRS = set([
    ".git", ".idea", ".vscode", ".gradle", "node_modules", "target",
    "build", "dist", "out", "coverage", "vendor", "__pycache__",
    ".cmbdevops", ".codereview", ".cmbdevclaw", ".autobizdevops",
])


# ── 读用户给的测试目标（前后端路径） ────────────────────────────────────────


def targets_path(feature_dir):
    """``<FEATURE_DIR>/review/test-targets.json`` 的位置。"""
    return os.path.join(feature_dir, "review", TARGETS_NAME)


def scope_path(feature_dir):
    """``<FEATURE_DIR>/review/test-scope.json`` 的位置。"""
    return os.path.join(feature_dir, "review", SCOPE_NAME)


def probe_path(feature_dir):
    """``<FEATURE_DIR>/review/evidence/env-probe.json`` 的位置。"""
    return os.path.join(feature_dir, "review", "evidence", PROBE_NAME)


def _read_targets_payload(feature_dir):
    """读 ``review/test-targets.json`` 的**原始内容**（不筛 key）。

    读不到 / 坏了都返回空字典 —— **不猜路径，也不编启动方式**。
    """
    path = targets_path(feature_dir)
    if not os.path.isfile(path):
        return {}
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return {}
    try:
        payload = json.load(handle)
    except Exception:
        return {}
    finally:
        handle.close()
    if not isinstance(payload, dict):
        return {}
    return payload


def read_targets(feature_dir):
    """读技能交互时落下的测试目标（前后端仓库路径等）。

    返回 ``{"backend": {...}, "frontend": {...}}``；
    读不到就返回空字典 —— **不猜路径**。

    **只挑前后端两段** —— ``browser`` 段是给「测试前置条件」用的，
    由 :func:`read_conditions` 直接读原始文件，不走这里。
    """
    payload = _read_targets_payload(feature_dir)
    result = {}
    for key in ("backend", "frontend"):
        value = payload.get(key)
        if isinstance(value, dict):
            result[key] = value
        elif isinstance(value, STRING_TYPES) and value.strip():
            result[key] = {"path": value.strip()}
    return result


# ── 模块识别 ───────────────────────────────────────────────────────────────


def _read_text(path):
    try:
        handle = io.open(path, encoding="utf-8", errors="replace")
    except Exception:
        return ""
    try:
        return handle.read()
    except Exception:
        return ""
    finally:
        handle.close()


def _ancestor_with(repo_root, rel_path, marker):
    """从改动文件往上找最近的一层含 ``marker`` 的目录（相对仓库根）。

    **返回 ``None`` 表示没找到**；找到的可能是空串 —— 那是**仓库根**
    （单包项目：``package.json`` 就在根上）。空串与「没找到」是两回事，
    以前混在一起 → 单包前端项目被判成「没有模块、不是 node 项目」。
    """
    parts = rel_path.replace("\\", "/").split("/")
    for index in range(len(parts) - 1, -1, -1):
        candidate = os.path.join(repo_root, *parts[:index]) if index else repo_root
        if os.path.isfile(os.path.join(candidate, marker)):
            relative = "/".join(parts[:index])
            return relative
    return None


def _module_of(repo_root, rel_path):
    """改动文件属于哪个模块。

    - Maven：最近的含 ``pom.xml`` 的祖先目录；
    - Gradle：最近的含 ``build.gradle`` / ``build.gradle.kts`` 的祖先目录；
    - Node：最近的含 ``package.json`` 的祖先目录；
    - Python：最近的含 ``pyproject.toml`` / ``setup.py`` 等标记的祖先目录；
    - 都没有：取文件所在的第一层目录（至少有个说法，不空着）。

    **先按文件类型挑标记** —— 仓库根同时有 ``package.json`` 和
    ``pyproject.toml``（前端 + 脚本工具）时，``.py`` 文件归 Python 模块，
    ``.ts`` 文件归 Node 模块，不能一律落到先命中的那个。

    返回 ``(模块名, 构建文件标记)`` —— 模块名是空串表示**模块就是仓库根**。
    """
    extension = rel_path.replace("\\", "/").rsplit(".", 1)[-1].lower()
    if extension == "py":
        markers = _PYTHON_MARKERS
    elif extension in ("java", "kt", "kts", "scala", "groovy"):
        markers = ("pom.xml", "build.gradle", "build.gradle.kts")
    elif extension in ("ts", "tsx", "js", "jsx", "vue", "mjs", "cjs"):
        markers = ("package.json",)
    else:
        markers = ("pom.xml", "build.gradle", "build.gradle.kts", "package.json")
    for marker in markers:
        relative = _ancestor_with(repo_root, rel_path, marker)
        if relative is not None:
            return relative, marker
    parts = rel_path.replace("\\", "/").split("/")
    if len(parts) > 1:
        return parts[0], ""
    return "", ""


def _repo_fingerprint(repo_root):
    """仓库 HEAD + 工作区状态指纹；不是 git 仓库返回空（不缓存）。"""
    def git(args, timeout=10):
        try:
            process = subprocess.run(
                ["git", "-C", repo_root] + list(args),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=timeout, check=False)
            return process.stdout if process.returncode == 0 else b""
        except Exception:
            return b""
    head = git(["rev-parse", "HEAD"])
    if not head:
        return ""
    status = git(["status", "--porcelain", "-z", "--untracked-files=all"], 20)
    return hashlib.sha256(head + b"\0" + status).hexdigest()


def _cache_path(name, repo_root):
    key = hashlib.md5(os.path.abspath(repo_root).encode("utf-8")).hexdigest()[:16]
    return os.path.join(tempfile.gettempdir(), "autobizdevops-scope-%s-%s.json" % (name, key))


def _cache_get(name, repo_root, fingerprint, params_key):
    if not fingerprint:
        return None
    try:
        with io.open(_cache_path(name, repo_root), encoding="utf-8") as handle:
            payload = json.load(handle)
    except (IOError, OSError, ValueError):
        return None
    if (isinstance(payload, dict) and payload.get("fingerprint") == fingerprint
            and payload.get("paramsKey") == params_key):
        return payload.get("payload")
    return None


def _cache_set(name, repo_root, fingerprint, params_key, payload):
    if not fingerprint:
        return
    try:
        target = _cache_path(name, repo_root)
        temp = target + ".tmp"
        with io.open(temp, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "fingerprint": fingerprint,
                "paramsKey": params_key,
                "payload": payload,
            }, ensure_ascii=False))
        os.replace(temp, target)
    except (IOError, OSError, ValueError):
        pass


def _all_files(repo_root):
    """仓库里的全部文件（相对路径）—— 用来找真正存在的测试文件。

    **只读**；跳过 ``.git`` 与常见构建输出目录。结果按仓库指纹缓存，
    避免准备阶段多次调用重复遍历。
    """
    fingerprint = _repo_fingerprint(repo_root)
    cached = _cache_get("all-files", repo_root, fingerprint, "")
    if isinstance(cached, list):
        return cached
    skip_dirs = (".git", "node_modules", "target", "build", "dist", ".idea",
                 "__pycache__", ".gradle", "venv", ".venv", "out")
    found = []
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = [name for name in dirs if name not in skip_dirs]
        for name in files:
            absolute = os.path.join(root, name)
            relative = os.path.relpath(absolute, repo_root).replace("\\", "/")
            found.append(relative)
    _cache_set("all-files", repo_root, fingerprint, "", found)
    return found


def _test_candidates(rel_path, all_files):
    """改动文件可能对应的测试文件（只认仓库里**真实存在**的）。"""
    path = rel_path.replace("\\", "/")
    candidates = []
    name = path.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0]
    extension = name.rsplit(".", 1)[-1] if "." in name else ""

    if extension in ("java", "kt", "scala", "groovy"):
        directory = path.rsplit("/", 1)[0] if "/" in path else ""
        package = directory
        for source in ("java", "kotlin", "scala", "groovy"):
            package = package.replace("src/main/" + source, "src/test/" + source)
        suffixes = {
            "kt": ("Test", "Tests", "IT", "Spec"),
            "scala": ("Spec", "Suite", "Test", "Tests", "IT"),
            "groovy": ("Spec", "Test", "Tests", "IT"),
        }.get(extension, _JAVA_TEST_SUFFIXES)
        for suffix in suffixes:
            candidates.append("%s/%s%s.%s" % (package, stem, suffix, extension))
    elif extension == "py":
        directory = path.rsplit("/", 1)[0] if "/" in path else ""
        locations = [directory]
        parts = directory.split("/") if directory else []
        # 每一级祖先下的 ``tests/`` / ``test/`` —— Python 的测试不一定与被测
        # 文件同目录，仓库根的 ``tests/`` 才是主流写法。
        for index in range(len(parts)):
            base = "/".join(parts[:index])
            for sub in ("tests", "test"):
                locations.append("%s/%s" % (base, sub) if base else sub)
        if parts and parts[0] == "src" and len(parts) > 1:
            # ``src/<pkg>/mod.py`` → ``tests/<pkg>/test_mod.py``
            tail = "/".join(parts[1:])
            for sub in ("tests", "test"):
                locations.append("%s/%s" % (sub, tail))
        seen_locations = []
        for location in locations:
            if location in seen_locations:
                continue
            seen_locations.append(location)
            for pattern in ("test_%s.py", "%s_test.py"):
                candidates.append("%s/%s" % (location, pattern % stem)
                                  if location else pattern % stem)
    elif extension in ("ts", "tsx", "js", "jsx", "vue"):
        directory = path.rsplit("/", 1)[0] if "/" in path else ""
        for suffix in _JS_TEST_SUFFIXES:
            candidates.append("%s/%s%s%s" % (directory, stem, suffix, extension))
            candidates.append("%s/__tests__/%s%s" % (directory, stem, extension))
        candidates.append("%s/%s.test.%s" % (directory, stem, extension))
        candidates.append("%s/%s.spec.%s" % (directory, stem, extension))

    existing = set(all_files)
    hits = []
    for candidate in candidates:
        if candidate in existing and candidate not in hits:
            hits.append(candidate)
    return hits


def _java_test_framework(repo_root, test_files):
    """静态识别测试源码使用的 JUnit 代际，供准备阶段核对 provider。"""
    frameworks = set()
    for relative in test_files or []:
        text = _read_text(os.path.join(repo_root, relative.replace("/", os.sep)))
        framework = _java_framework_from_text(text)
        if framework != "unknown":
            frameworks.add(framework)
    if len(frameworks) > 1:
        return "mixed"
    return next(iter(frameworks)) if frameworks else "unknown"


# ── JUnit 4 能不能被 surefire 发现（静态判定） ──────────────────────────
#
# **JUnit 4 遇上 JUnit Platform provider 会被静默跳过** ——
# 缺 ``junit-vintage-engine`` 时，surefire 只认 JUnit 5 的 ``@Test``，
# ``@RunWith(JUnit4.class)`` 的类**一次都不执行**，而
# ``-DfailIfNoTests=false`` 让结果表现为「成功但 0 条」。
#
# pom.xml 用 ElementTree 解析：注释里的依赖不算，目标模块与本地 parent
# 分开核对。静态看不到的传递依赖一律标 unknown，不拿别模块的 vintage
# 冒充目标模块具备发现能力。

_VINTAGE_ARTIFACT = "junit-vintage-engine"
_PLATFORM_PROVIDER_ARTIFACT = "junit-platform-surefire-provider"
_JUNIT4_ARTIFACT = "junit:junit"
_JUNIT4_PROVIDER_ARTIFACT = "surefire-junit4"
_SUREFIRE_PLUGIN_ARTIFACT = "maven-surefire-plugin"
_POM_SCAN_LIMIT = 40


def _java_framework_from_text(text):
    """按 import / 全限定注解识别 JUnit 代际，不靠测试文件名。"""
    has5 = bool(re.search(r"\borg\.junit\.jupiter(?:\.|\b)", text))
    has5 = has5 or "@org.junit.jupiter.api.Test" in text
    has4 = bool(re.search(r"\bimport\s+(?:static\s+)?org\.junit\.(?:Test|Assert|runner|runners)\b",
                          text))
    has4 = has4 or bool(re.search(r"\bimport\s+(?:static\s+)?org\.junit\.\*\s*;", text))
    has4 = has4 or "@org.junit.Test" in text or "@RunWith" in text
    if has4 and has5:
        return "mixed"
    if has5:
        return "junit5"
    if has4:
        return "junit4"
    return "unknown"


def _scan_java_test_sources(repo_root, test_files=None):
    """扫描所有 ``src/test/**/*.java`` → ``[{path, module, framework}]``。

    文件名可以完全不叫 ``*Test.java``；判据是源码里的 JUnit 注解/import。
    ``test_files`` 只是补充显式文件，不会把扫描收窄回文件名候选。
    """
    if not repo_root or not os.path.isdir(repo_root):
        return []
    fingerprint = _repo_fingerprint(repo_root)
    params_key = "|".join(sorted(str(item) for item in (test_files or [])))
    cached = _cache_get("java-test-sources", repo_root, fingerprint, params_key)
    if isinstance(cached, list):
        return cached
    paths = []
    seen = set()
    for root, dirs, names in os.walk(repo_root):
        dirs[:] = [name for name in dirs if name not in _SKIP_DIRS]
        parts = os.path.relpath(root, repo_root).replace("\\", "/").split("/")
        if "src" not in parts or "test" not in parts:
            continue
        src_index = parts.index("src")
        if src_index + 1 >= len(parts) or parts[src_index + 1] != "test":
            continue
        for name in names:
            if not name.endswith(".java"):
                continue
            relative = os.path.relpath(os.path.join(root, name), repo_root)
            relative = relative.replace("\\", "/")
            if relative not in seen:
                seen.add(relative)
                paths.append(relative)
    for relative in test_files or []:
        if not isinstance(relative, str):
            continue
        relative = relative.replace("\\", "/")
        if relative.endswith(".java") and relative not in seen:
            seen.add(relative)
            paths.append(relative)
    result = []
    for relative in paths:
        text = _read_text(os.path.join(repo_root, relative.replace("/", os.sep)))
        if not text:
            continue
        result.append({
            "path": relative,
            "module": _ancestor_with(repo_root, relative, "pom.xml"),
            "framework": _java_framework_from_text(text),
        })
    _cache_set("java-test-sources", repo_root, fingerprint, params_key, result)
    return result


def _xml_local(tag):
    return (tag or "").rsplit("}", 1)[-1]


def _xml_children(element, name):
    if element is None:
        return []
    return [item for item in list(element) if _xml_local(item.tag) == name]


def _xml_child(element, name):
    items = _xml_children(element, name)
    return items[0] if items else None


def _xml_text(element, name):
    child = _xml_child(element, name)
    return (child.text or "").strip() if child is not None else ""


def _read_pom(path):
    try:
        root = ElementTree.parse(path).getroot()
    except Exception as error:
        return None, str(error)
    if _xml_local(root.tag) != "project":
        return None, u"根元素不是 project"
    return root, ""


def _pom_artifacts(root):
    """当前 POM 声明的依赖与 plugin（含 plugin dependency）→ ``(依赖, 插件)``。"""
    dependencies = set()
    plugins = set()
    for dependency in _xml_children(_xml_child(root, "dependencies"), "dependency"):
        group = _xml_text(dependency, "groupId")
        artifact = _xml_text(dependency, "artifactId")
        if artifact:
            dependencies.add("%s:%s" % (group, artifact) if group else artifact)
    build = _xml_child(root, "build")
    for container in (build, _xml_child(build, "pluginManagement")):
        for plugin in _xml_children(_xml_child(container, "plugins"), "plugin"):
            group = _xml_text(plugin, "groupId")
            artifact = _xml_text(plugin, "artifactId")
            if artifact:
                plugins.add("%s:%s" % (group, artifact) if group else artifact)
            for dependency in _xml_children(_xml_child(plugin, "dependencies"),
                                            "dependency"):
                dep_group = _xml_text(dependency, "groupId")
                dep_artifact = _xml_text(dependency, "artifactId")
                if dep_artifact:
                    dependencies.add("%s:%s" % (dep_group, dep_artifact)
                                     if dep_group else dep_artifact)
    return dependencies, plugins


def _local_parent_artifacts(repo_root, pom_path):
    """沿本地 ``parent/relativePath`` 合并声明 → ``(依赖, 插件, 未知, 说明)``。"""
    dependencies = set()
    plugins = set()
    unknown = False
    notes = []
    seen = set()
    current = os.path.abspath(pom_path)
    repo_root = os.path.abspath(repo_root)
    while current and current not in seen:
        seen.add(current)
        root, error = _read_pom(current)
        if root is None:
            unknown = True
            notes.append(u"%s 解析失败：%s" % (os.path.relpath(current, repo_root), error))
            break
        own_dependencies, own_plugins = _pom_artifacts(root)
        dependencies.update(own_dependencies)
        plugins.update(own_plugins)
        parent = _xml_child(root, "parent")
        if parent is None:
            break
        relative = _xml_text(parent, "relativePath") or "../pom.xml"
        parent_path = os.path.abspath(os.path.join(os.path.dirname(current), relative))
        # 本地 parent 必须在仓库内；外部 parent 的传递依赖静态不可见。
        if parent_path != repo_root and not parent_path.startswith(repo_root + os.sep):
            unknown = True
            notes.append(u"外部 parent %s:%s 的依赖无法静态确认" % (
                _xml_text(parent, "groupId"), _xml_text(parent, "artifactId")))
            break
        if not os.path.isfile(parent_path):
            unknown = True
            notes.append(u"本地 parent 不存在：%s" % os.path.relpath(parent_path, repo_root))
            break
        current = parent_path
    else:
        unknown = True
        notes.append(u"本地 parent 链存在循环")
    return dependencies, plugins, unknown, notes


def _pom_target_modules(repo_root, poms, target_modules=None):
    """目标模块目录；``target_modules=None`` 时检查仓库内全部 POM。"""
    if target_modules is None:
        return set(os.path.dirname(os.path.relpath(pom, repo_root)).replace("\\", "/")
                   for pom in poms)
    modules = set()
    for module in target_modules or []:
        module = "" if module == "(仓库根)" else (module or "").replace("\\", "/")
        pom = os.path.join(repo_root, module.replace("/", os.sep), "pom.xml")
        if os.path.isfile(pom):
            modules.add(module)
    return modules


def detect_junit4_discovery(repo_root, test_files=None, target_modules=None):
    """JUnit 4 的测试类**能不能被 surefire 发现** → 判定结果。

    返回 ``{"framework", "hasVintage", "hasPlatformProvider", "hasJUnit4",
    "verdict", "commands", "detail", "modules", "transitiveUnknown"}``。

    - 扫 ``src/test`` 下**所有** Java 文件，不按 ``*Test.java`` 文件名筛选；
    - 只核对目标模块 POM 与可解析的本地 parent，忽略 XML 注释；
    - ``maven-surefire-plugin``（现代 Surefire）与显式 Platform provider 都认；
    - 未直接声明 Vintage / JUnit 4 provider 时，传递依赖**无法确认**，
      判 ``unknown``，不把「可能可跑」写成 ``ok``。
    """
    result = {
        "framework": "unknown",
        "hasVintage": False,
        "hasPlatformProvider": False,
        "hasJUnit4": False,
        "hasJUnit4Provider": False,
        "verdict": "unknown",
        "detail": u"",
        "commands": [],
        "modules": [],
        "transitiveUnknown": False,
    }
    if not repo_root or not os.path.isdir(repo_root):
        return result

    fingerprint = _repo_fingerprint(repo_root)
    params_key = "|".join((
        ",".join(sorted(str(item) for item in (target_modules or []))),
        ",".join(sorted(str(item) for item in (test_files or []))),
    ))
    cached = _cache_get("junit4-discovery", repo_root, fingerprint, params_key)
    if isinstance(cached, dict):
        return cached

    poms = []
    for root, dirs, names in os.walk(repo_root):
        dirs[:] = [name for name in dirs if name not in _SKIP_DIRS]
        if "pom.xml" in names:
            poms.append(os.path.join(root, "pom.xml"))
        if len(poms) >= _POM_SCAN_LIMIT:
            break
    selected_modules = _pom_target_modules(repo_root, poms, target_modules)
    sources = _scan_java_test_sources(repo_root, test_files)
    if target_modules is not None:
        sources = [item for item in sources if item.get("module") in selected_modules]
    frameworks = set(item["framework"] for item in sources)
    frameworks.discard("unknown")
    framework = "mixed" if len(frameworks) > 1 else (next(iter(frameworks))
                                                     if frameworks else "unknown")
    result["framework"] = framework

    module_names = set(selected_modules)
    module_names.update(item["module"] for item in sources
                        if item.get("module") is not None)
    module_results = []
    aggregate_vintage = aggregate_platform = aggregate_junit4 = aggregate_j4_provider = False
    transitive_unknown = False
    junit4_details = []
    commands = []
    for module in sorted(module_names):
        module_sources = [item for item in sources if item.get("module") == module]
        module_frameworks = set(item["framework"] for item in module_sources)
        module_frameworks.discard("unknown")
        module_framework = "mixed" if len(module_frameworks) > 1 else (
            next(iter(module_frameworks)) if module_frameworks else "unknown")
        pom = os.path.join(repo_root, module.replace("/", os.sep), "pom.xml")
        dependencies = set()
        plugins = set()
        parent_unknown = False
        notes = []
        pom_relative = os.path.relpath(pom, repo_root).replace("\\", "/")
        if os.path.isfile(pom):
            dependencies, plugins, parent_unknown, notes = _local_parent_artifacts(
                repo_root, pom)
        else:
            parent_unknown = True
            notes.append(u"目标模块没有可解析的 pom.xml")
        vintage = any(item == _VINTAGE_ARTIFACT or item.endswith(":" + _VINTAGE_ARTIFACT)
                      for item in dependencies)
        platform = any(item == _PLATFORM_PROVIDER_ARTIFACT or
                       item.endswith(":" + _PLATFORM_PROVIDER_ARTIFACT)
                       for item in dependencies | plugins)
        junit4 = any(item == "junit:junit" for item in dependencies)
        j4_provider = any(item == _JUNIT4_PROVIDER_ARTIFACT or
                          item.endswith(":" + _JUNIT4_PROVIDER_ARTIFACT)
                          for item in dependencies | plugins)
        modern_surefire = any(item == _SUREFIRE_PLUGIN_ARTIFACT or
                              item.endswith(":" + _SUREFIRE_PLUGIN_ARTIFACT)
                              for item in plugins)
        needs_junit4 = module_framework in ("junit4", "mixed")
        unknown_transitive = needs_junit4 and not (vintage or j4_provider)
        if not needs_junit4:
            verdict = "n/a"
            detail = u"该模块没认出 JUnit 4 写法"
        elif vintage or j4_provider:
            verdict = "ok"
            detail = (u"目标模块或本地 parent 直接声明了 %s，JUnit 4 可被 surefire 发现"
                      % (_VINTAGE_ARTIFACT if vintage else _JUNIT4_PROVIDER_ARTIFACT))
        else:
            verdict = "unknown"
            detail = (u"JUnit 4 测试类存在，但目标模块与本地 parent 没直接声明 "
                      u"%s / %s；传递依赖无法静态确认，**不能认定可发现**"
                      % (_VINTAGE_ARTIFACT, _JUNIT4_PROVIDER_ARTIFACT))
            if platform:
                detail += u"；已识别 Platform provider，缺 Vintage 时会静默跳过"
            elif modern_surefire:
                detail += u"；已识别现代 maven-surefire-plugin，provider 需实查"
        if needs_junit4 and parent_unknown:
            transitive_unknown = True
        if unknown_transitive:
            transitive_unknown = True
        aggregate_vintage = aggregate_vintage or vintage
        aggregate_platform = aggregate_platform or platform
        aggregate_junit4 = aggregate_junit4 or junit4
        aggregate_j4_provider = aggregate_j4_provider or j4_provider
        item = {
            "module": module or "(仓库根)",
            "pom": pom_relative,
            "framework": module_framework,
            "testFiles": [entry["path"] for entry in module_sources],
            "hasVintage": vintage,
            "hasPlatformProvider": platform,
            "hasJUnit4": junit4,
            "hasJUnit4Provider": j4_provider,
            "modernSurefire": modern_surefire,
            "transitiveUnknown": bool(parent_unknown or unknown_transitive),
            "verdict": verdict,
            "detail": detail,
            "dependencies": sorted(dependencies),
            "plugins": sorted(plugins),
        }
        if notes:
            item["notes"] = notes
        module_results.append(item)
        if needs_junit4:
            junit4_details.append(u"%s：%s" % (item["module"], detail))
            prefix = "mvn -o -f %s/pom.xml" % module if module else "mvn -o"
            commands.append(
                prefix + " dependency:tree -Dincludes=org.junit.vintage:junit-vintage-engine,"
                "org.junit.platform:junit-platform-surefire-provider,"
                "org.apache.maven.surefire:surefire-junit4")

    # 有 JUnit 4 源码但无法归入任何 POM 模块时，同样不能假装可发现。
    unmapped = [item for item in sources
                if item.get("framework") in ("junit4", "mixed")
                and item.get("module") is None]
    if unmapped:
        transitive_unknown = True
        junit4_details.append(u"JUnit 4 源码不在任何 pom.xml 模块内：%s" %
                              u"、".join(item["path"] for item in unmapped[:5]))
    if framework in ("junit4", "mixed"):
        if junit4_details and all(item["verdict"] == "ok" for item in module_results
                                  if item["framework"] in ("junit4", "mixed")) and not unmapped:
            result["verdict"] = "ok"
        else:
            result["verdict"] = "unknown"
        result["detail"] = u"\n".join(junit4_details) or u"JUnit 4 源码的模块无法确认"
    else:
        result["verdict"] = "n/a"
        result["detail"] = u"没认出 JUnit 4 写法（只有 JUnit 5 / 未知）"
    result["hasVintage"] = aggregate_vintage
    result["hasPlatformProvider"] = aggregate_platform
    result["hasJUnit4"] = aggregate_junit4
    result["hasJUnit4Provider"] = aggregate_j4_provider
    result["modules"] = module_results
    result["transitiveUnknown"] = transitive_unknown
    result["commands"] = commands
    _cache_set("junit4-discovery", repo_root, fingerprint, params_key, result)
    return result



def _maven_test_disabled(repo_root, module):
    """这个模块的 pom 把测试执行关掉了吗 —— ``{disabled, detail, sources}``。

    **为什么要查** —— pom 里写死 ``<skipTests>true</skipTests>`` 时，
    任何 ``mvn test`` 都是「BUILD SUCCESS + 0 条用例」。旧实现照给命令，
    于是出现「一条永远跑不出用例的命令」，还容易被当成「跑过了」。

    **命令行改不动它** —— ``skipTests`` 是只读属性，``-DskipTests=false``
    对 pom 里写死的值无效（实测 6 种覆盖写法全不生效），只能改 pom。

    认三种写法：``<skipTests>``、``<maven.test.skip>``、surefire 的 ``<skip>``。
    """
    result = {"disabled": False, "detail": u"", "sources": []}
    if not repo_root or not os.path.isdir(repo_root):
        return result
    candidates = []
    if module:
        candidates.append(os.path.join(repo_root, *module.split("/"), "pom.xml"))
    candidates.append(os.path.join(repo_root, "pom.xml"))
    for pom in candidates:
        if not os.path.isfile(pom):
            continue
        text = _read_text(pom)
        if not text:
            continue
        relative = os.path.relpath(pom, repo_root).replace("\\", "/")
        # **先摘掉 ``<parent>`` 块** —— 父 POM 里的 skip 会影响本模块，
        # 但那是「继承来的」，要单独说明，不能当成本模块写死的。
        for tag in ("skipTests", "maven.test.skip"):
            match = re.search(r"<%s>\s*true\s*</%s>" % (tag, tag), text,
                               flags=re.I)
            if match:
                result["disabled"] = True
                result["sources"].append(u"%s 的 <%s>true</%s>"
                                         % (relative, tag, tag))
        if re.search(r"<skip>\s*true\s*</skip>", text, flags=re.I):
            result["disabled"] = True
            result["sources"].append(u"%s 的 surefire <skip>true</skip>"
                                     % relative)
    if result["disabled"]:
        result["detail"] = (
            u"工程把测试执行关掉了：%s。"
            u"这样跑出来的任何命令都是「0 条用例」，**不算跑过**；"
            u"命令行覆盖不了（skipTests 是只读属性），要先改 pom 或用专门的测试入口。"
            % u"；".join(result["sources"]))
    return result


def _commands_for(module, marker, test_files, stack, repo_root=""):
    """按技术栈给出建议的测试命令。

    **只给「本次改动相关」的命令** —— 永远不生成全量跑法
    （``npm test`` / ``mvn test`` / ``pytest`` 跑整个仓库那种）。

    ## 为什么不给全量命令

    全量跑法有两个问题：一是**时间**（test 节点本来就有 90 分钟预算，
    一次全量就能烧光）；二是**信号**（全量里几十个不相关的失败会把
    本次改动的问题淹掉，报告里也说不清「这次改动到底跑没跑过」）。

    没有对应测试文件时**不给命令** —— 不给比给一条偷偷跑全量的命令好。
    这种改动会进 ``untested``，报告里如实写「这部分没测到」。
    """
    commands = []
    if marker == "pom.xml":
        root_pom = not repo_root or os.path.isfile(os.path.join(repo_root, "pom.xml"))
        if module and not root_pom:
            prefix = "mvn -q -f %s/pom.xml" % module
        elif module:
            prefix = "mvn -q -pl %s -am" % module
        else:
            prefix = "mvn -q"
        if test_files:
            classes = [item.rsplit("/", 1)[-1].rsplit(".", 1)[0]
                       for item in test_files]
            commands.append("%s test -Dtest=%s" % (prefix, ",".join(classes)))
        else:
            commands.append("%s test" % prefix)
    elif marker in ("build.gradle", "build.gradle.kts"):
        artifact = module.replace("/", ":") if module else u""
        if test_files:
            classes = [item.rsplit("/", 1)[-1].rsplit(".", 1)[0]
                       for item in test_files]
            # **Gradle 的 ``--tests`` 不接受逗号分隔** —— ``--tests A,B``
            # 会被当成一个不存在的模式，一条用例都匹配不到（静默 0 条）。
            selectors = " ".join("--tests %s" % item for item in classes)
            if artifact:
                commands.append("./gradlew :%s:test %s" % (artifact, selectors))
            else:
                commands.append("./gradlew test %s" % selectors)
        elif artifact:
            commands.append("./gradlew :%s:test" % artifact)
        else:
            commands.append("./gradlew test")
    elif marker == "package.json":
        # **没有对应测试文件就不给命令** —— ``npm test`` 是全量跑法。
        if test_files:
            commands.append("npm test -- %s" % " ".join(test_files))
    elif marker in _PYTHON_MARKERS or stack == "python":
        if test_files:
            commands.append("python -m pytest %s" % " ".join(test_files))
    return commands


def _stack_of(repo_root, marker):
    if marker in ("pom.xml", "build.gradle", "build.gradle.kts"):
        return "java"
    if marker == "package.json":
        return "node"
    if marker in _PYTHON_MARKERS:
        return "python"
    return ""


# ── 回归范围提示 ───────────────────────────────────────────────────────────
#
# **改动落在公共代码上，只跑改动模块是不够的** —— 公共 util / 实体 / 序列化
# 改一处，依赖它的模块都受影响。这里按**路径里的公共段名**给出提示。
#
# **这是提示不是判定** —— 静态看不全依赖图，所以措辞是「建议」，由人确认。
_SHARED_SEGMENTS = (
    "common", "commons", "shared", "util", "utils", "base", "core",
    "framework", "entity", "entities", "dto", "vo", "bo", "po", "constant",
    "constants", "enums", "enum", "serializer", "config", "configuration",
)


def _shared_reason(rel_path):
    """这个改动是不是落在公共代码上 —— 是的话给一句理由。"""
    parts = rel_path.replace("\\", "/").split("/")
    hits = []
    for part in parts[:-1]:
        lowered = part.lower()
        for marker in _SHARED_SEGMENTS:
            if lowered == marker or lowered.startswith(marker + "-") \
                    or lowered.endswith("-" + marker) \
                    or ("-" + marker + "-") in lowered:
                if marker not in hits:
                    hits.append(marker)
                break
    if not hits:
        return ""
    return "改动落在公共代码（%s）" % "、".join(hits)


def _regression_hints(modules):
    """按模块算「要不要扩大回归范围」的提示。

    返回 ``[{"module", "reason", "suggestion"}]`` —— **空的表示不用扩大**。
    """
    hints = []
    for entry in modules:
        reasons = []
        for rel_path in entry.get("changedFiles") or []:
            reason = _shared_reason(rel_path)
            if reason and reason not in reasons:
                reasons.append(reason)
        if not reasons:
            continue
        hints.append({
            "module": entry.get("name") or "(仓库根)",
            "reason": "；".join(reasons),
            "suggestion": "只跑本模块的测试可能漏 —— "
                          "确认依赖它的模块要不要一起回归（由人判断）",
        })
    return hints



def read_env_probe(feature_dir):
    """读**环境资源探测产物** ``review/evidence/env-probe.json``。

    形状::

        {
          "checkedAt": "2026-11-19T10:20:00",
          "resources": [
            {"type": "ddl", "name": "t_staff_export 表",
             "ready": true, "method": "查 information_schema.tables（只读）",
             "detail": "查到 1 行"}
          ]
        }

    **就绪状态以这份产物为准** —— 清单（``test-targets.json``）只管
    「有哪些资源、谁来建、怎么查」，**不写结论**。

    返回 ``{"checkedAt": str, "resources": [{"type", "name", "ready",
    "method", "detail"}]}``；读不到就是空 —— **没探测过就是没探测过**。
    """
    path = probe_path(feature_dir)
    if not os.path.isfile(path):
        return {"checkedAt": "", "resources": []}
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return {"checkedAt": "", "resources": []}
    try:
        payload = json.load(handle)
    except Exception:
        return {"checkedAt": "", "resources": []}
    finally:
        handle.close()
    # **解析只有一份** —— 与证据收编用的是同一个解析器。
    try:
        from . import evidence as review_evidence
        return review_evidence.parse_env_probe(payload)
    except Exception:
        return {"checkedAt": "", "resources": []}


def _probe_index(probe):
    """探测结果按 ``type|name`` 建索引（同名不同类型分开）。"""
    index = {}
    for item in (probe or {}).get("resources") or []:
        name = item.get("name")
        if not name:
            continue
        kind = item.get("type") or ""
        index["%s|%s" % (kind, name)] = item
        index.setdefault("|%s" % name, item)
    return index


def read_conditions(feature_dir):
    """**测试前置条件** —— 启动方式 / 权限控制 / 认证信息 / 浏览器测试 /
    要手工创建的环境资源 / 被测代码版本。

    从 ``review/test-targets.json`` 读（那份文件是技能交互时问用户后落下的）。
    **读不到就是没问过** —— 不编启动方式，也不编认证方式。

    约定的字段（缺哪个就少哪项，不报错）::

        {
          "backend": {
            "path": "D:\\\\work\\\\backend",
            "launch": "mvn spring-boot:run -pl ruoyi-admin",
            "baseUrl": "http://localhost:8080",
            "auth": {"enabled": true, "type": "jwt",
                     "howToGet": "用测试用户登录拿 token，不硬编码"}
          },
          "frontend": {"path": "...", "launch": "npm run dev"},
          "browser": {"enabled": true, "manualLogin": true,
                      "note": "登录这一步由用户在宿主内置浏览器里手动完成"},
          "codeRef": {"branch": "feature/x", "commit": "abc1234"},
          "envName": "测试环境 A",
          "envResources": [
            {"type": "ddl", "name": "t_staff_export 表",
             "howToCreate": "手工跑 DB 流水线（应用账号无 DDL 权限）",
             "check": "查 information_schema.tables（只读）"}
          ]
        }

    ``envResources`` 是**要手工创建的环境资源**（DDL / ES 索引 / Kafka topic…）：
    应用账号权限不够，只能走流水线建。``type`` 是自由字符串 ——
    新增资源类型直接加条目，这里不用改代码。

    **就绪状态不看这份文件** —— 只看 ``review/evidence/env-probe.json``
    的探测结果（见 :func:`read_env_probe`）。每条资源有三态：
    ``ready``（探测到已就绪）/ ``notReady``（探测到未就绪）/
    ``unchecked``（压根没探测）。**后两态都按未就绪算**（没确认过就是没就绪）。
    """
    targets = _read_targets_payload(feature_dir)
    conditions = {"backend": {}, "frontend": {}, "browser": {},
                  "envResources": [], "codeRef": {}, "envName": ""}

    for key in ("backend", "frontend"):
        part = targets.get(key)
        if not isinstance(part, dict):
            continue
        item = {}
        path = part.get("path")
        if isinstance(path, STRING_TYPES) and path.strip():
            item["path"] = path.strip()
        for field in ("launch", "baseUrl", "probeBaseUrl", "note"):
            value = part.get(field)
            if isinstance(value, STRING_TYPES) and value.strip():
                item[field] = value.strip()
        auth = part.get("auth")
        if isinstance(auth, dict):
            cleaned = {}
            for field in ("enabled", "type", "howToGet", "note", "signature",
                          "keySource", "timestamp", "nonce", "headersFromEnv"):
                value = auth.get(field)
                if value is None:
                    continue
                if isinstance(value, STRING_TYPES):
                    if value.strip():
                        # 认证说明可能误写 token/密码；读给报告/日志前先脱敏。
                        from . import probe as review_probe
                        cleaned[field] = review_probe.redact_sensitive_text(
                            value.strip(), 500)
                else:
                    from . import probe as review_probe
                    cleaned[field] = review_probe.sanitize_auth({field: value}).get(field)
            if cleaned:
                item["auth"] = cleaned
        conditions[key] = item
    browser = targets.get("browser")
    if isinstance(browser, dict):
        item = {}
        for field in ("enabled", "manualLogin", "userVisibleOutput", "note", "baseUrl"):
            value = browser.get(field)
            if value is None:
                continue
            if isinstance(value, STRING_TYPES):
                if value.strip():
                    item[field] = value.strip()
            else:
                item[field] = value
        conditions["browser"] = item
    resources = targets.get("envResources")
    if isinstance(resources, list):
        probe = read_env_probe(feature_dir)
        index = _probe_index(probe)
        conditions["envProbeCheckedAt"] = probe.get("checkedAt") or ""
        for entry in resources:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if not (isinstance(name, STRING_TYPES) and name.strip()):
                continue
            item = {"name": name.strip()}
            for field in ("type", "howToCreate", "check", "note"):
                value = entry.get(field)
                if isinstance(value, STRING_TYPES) and value.strip():
                    item[field] = value.strip()
            # **就绪状态以探测产物为准** —— 清单里不再有 ``ready``。
            kind = item.get("type") or ""
            found = index.get("%s|%s" % (kind, item["name"]))
            if found is None:
                found = index.get("|%s" % item["name"])
            if found is None:
                item["ready"] = False
                item["state"] = "unchecked"
            elif found.get("ready") is True:
                item["ready"] = True
                item["state"] = "ready"
                for field in ("method", "detail"):
                    if found.get(field):
                        item[field] = found[field]
            else:
                item["ready"] = False
                item["state"] = "notReady"
                for field in ("method", "detail"):
                    if found.get(field):
                        item[field] = found[field]
            conditions["envResources"].append(item)
    else:
        conditions["envProbeCheckedAt"] = read_env_probe(feature_dir).get("checkedAt") or ""

    # **被测代码版本** —— 证据对不对得上这份代码，全靠它。
    code_ref = targets.get("codeRef")
    if isinstance(code_ref, dict):
        item = {}
        for field in ("branch", "commit", "tag"):
            value = code_ref.get(field)
            if isinstance(value, STRING_TYPES) and value.strip():
                item[field] = value.strip()
        conditions["codeRef"] = item
    env_name = targets.get("envName")
    if isinstance(env_name, STRING_TYPES) and env_name.strip():
        conditions["envName"] = env_name.strip()
    return conditions


def env_resource_state(item):
    """一条环境资源的就绪状态 —— ``ready`` / ``notReady`` / ``unchecked``。"""
    state = item.get("state")
    if state in ("ready", "notReady", "unchecked"):
        return state
    return "ready" if item.get("ready") is True else "unchecked"


def env_resource_ready(item):
    """这条资源**探测到**就绪了吗（只有 ``ready`` 才算）。"""
    return env_resource_state(item) == "ready"


def env_resources_pending(conditions):
    """未就绪的环境资源 —— **没探测到就绪都算**（没确认就是没就绪）。"""
    return [item for item in (conditions.get("envResources") or [])
            if not env_resource_ready(item)]


def env_resources_unchecked(conditions):
    """**压根没探测过**的环境资源（区别于「探测了但没建好」）。"""
    return [item for item in (conditions.get("envResources") or [])
            if env_resource_state(item) == "unchecked"]


def env_resource_pending_names(conditions):
    """未就绪资源的名字（门禁与提示里点名用）。"""
    return [item.get("name") or "" for item in env_resources_pending(conditions)]



def conditions_summary(conditions):
    """前置条件压成一句话（报告与提示里用）。"""
    if not conditions:
        return ""
    parts = []
    for key, caption in (("backend", "后端"), ("frontend", "前端")):
        item = conditions.get(key) or {}
        if not item:
            continue
        text = caption
        if item.get("launch"):
            text += "启动：`%s`" % item["launch"]
        if item.get("baseUrl"):
            from . import probe as review_probe
            text += "，地址 %s" % (review_probe.safe_url_display(item["baseUrl"])
                                   or u"<非法地址已脱敏>")
        auth = item.get("auth") or {}
        if auth:
            if auth.get("enabled") is False:
                text += "，**接口无需认证**"
            else:
                kind = auth.get("type") or "有"
                text += "，%s权限控制" % kind
                if auth.get("howToGet"):
                    text += "（%s）" % auth["howToGet"]
                signature = auth.get("signature")
                if isinstance(signature, dict) and signature.get("algorithm"):
                    text += "，签名 %s" % signature["algorithm"]
                    if signature.get("keySource"):
                        text += "（密钥来源 %s）" % signature["keySource"]
        parts.append(text)
    browser = conditions.get("browser") or {}
    if browser:
        text = "浏览器端到端"
        if browser.get("enabled") is False:
            text += "（本次不做）"
        else:
            text += "（用宿主内置浏览器）"
            if browser.get("manualLogin"):
                text += "，登录由用户手动完成"
        if browser.get("note"):
            text += "：%s" % browser["note"]
        parts.append(text)
    resources = conditions.get("envResources") or []
    if resources:
        pending = env_resources_pending(conditions)
        unchecked = env_resources_unchecked(conditions)
        if pending:
            names = "、".join(item.get("name") or "" for item in pending)
            text = ("环境资源 %d 项需手工创建，**%d 项未就绪**（%s）—— "
                    "先跑流水线建好；受影响的用例记「未执行」，不 mock"
                    % (len(resources), len(pending), names))
            if unchecked:
                text += "（其中 %d 项还没探测过）" % len(unchecked)
        else:
            text = "环境资源 %d 项已就绪（手工创建）" % len(resources)
        checked_at = conditions.get("envProbeCheckedAt")
        if checked_at:
            text += "（探测时间 %s）" % checked_at
        parts.append(text)
    # **被测代码版本** —— 证据对不对得上这份代码。
    code_ref = conditions.get("codeRef") or {}
    if code_ref:
        text = "被测代码 %s" % (code_ref.get("commit") or code_ref.get("branch")
                                or "未标版本")
        if code_ref.get("branch") and code_ref.get("commit"):
            text = "被测代码 %s @ %s" % (code_ref["branch"], code_ref["commit"])
        parts.append(text)
    if conditions.get("envName"):
        parts.append("环境 %s" % conditions["envName"])
    return "；".join(parts)


def scope_for_repo(repo_root, changed_files, all_files=None):
    """算一个仓库的测试范围。

    返回 ``{"repoRoot", "changedFiles", "modules", "suggestedTests",
    "untested", "commands", "stack"}``。
    """
    changed = [item.replace("\\", "/") for item in (changed_files or [])]
    if all_files is None:
        all_files = _all_files(repo_root) if os.path.isdir(repo_root) else []

    modules = {}
    untested = []
    suggested = []
    stack = ""
    for rel_path in changed:
        module, marker = _module_of(repo_root, rel_path)
        stack = stack or _stack_of(repo_root, marker)
        entry = modules.setdefault(module, {"name": module, "marker": marker,
                                            "changedFiles": []})
        entry["changedFiles"].append(rel_path)
        hits = _test_candidates(rel_path, all_files)
        if hits:
            for hit in hits:
                if hit not in entry.setdefault("tests", []):
                    entry["tests"].append(hit)
                    if hit not in suggested:
                        suggested.append(hit)
        else:
            if rel_path not in untested:
                untested.append(rel_path)

    module_list = []
    commands = []
    disabled_modules = []
    for module in sorted(modules.keys()):
        entry = modules[module]
        item = {
            "name": entry["name"] or "(仓库根)",
            "marker": entry["marker"],
            "buildRoot": bool(entry["marker"] == "pom.xml"
                              and os.path.isfile(os.path.join(repo_root, "pom.xml"))),
            "changedFiles": entry["changedFiles"],
            "tests": entry.get("tests") or [],
        }
        if entry["marker"] == "pom.xml" and item["tests"]:
            item["testFramework"] = _java_test_framework(repo_root, item["tests"])
        # **工程把测试关掉了 → 不给命令** —— 给一条必然 0 用例的命令，
        # 等于把「没跑」伪装成「跑过」。改成明确结论 + 缺口说明。
        disabled = {"disabled": False, "detail": u"", "sources": []}
        if entry["marker"] == "pom.xml":
            disabled = _maven_test_disabled(repo_root, entry["name"])
            if disabled.get("disabled"):
                item["testsDisabled"] = disabled
                disabled_modules.append({"module": item["name"],
                                        "detail": disabled.get("detail") or u""})
                item["commands"] = []
                module_list.append(item)
                continue
        module_commands = _commands_for(entry["name"], entry["marker"],
                                        item["tests"], stack, repo_root=repo_root)
        item["commands"] = module_commands
        commands.extend(module_commands)
        module_list.append(item)

    hints = _regression_hints(module_list)

    # ── JUnit 4 能不能被 surefire 发现（静态判定） ───────────────────
    #
    # **这是准备阶段就该查的事** —— 缺 vintage engine 时 JUnit 4 的类
    # 会被静默跳过，表现为「绿但 0 条」，事后才发现就晚了。
    junit_discovery = None
    has_maven = stack == "java" or any(item.endswith("/pom.xml") or item == "pom.xml"
                                       for item in all_files)
    if has_maven:
        try:
            junit_discovery = detect_junit4_discovery(
                repo_root,
                target_modules=[entry["name"] for entry in module_list
                                if entry.get("marker") == "pom.xml"]
                if module_list else None)
        except Exception:
            junit_discovery = None

    # **为什么没有可执行的命令** —— 没有命令时要说清原因，
    # 否则读者以为「插件忘了跑」。前端没有对应测试文件时**不给全量命令**，
    # 这是有意的收窄，不是故障。
    gap = u""
    if disabled_modules:
        gap = (u"**工程把测试执行关掉了** —— %s。"
               u"这种状态下任何测试命令都是「0 条用例」，不能算跑过；"
               u"要么改 pom 解除，要么在 review/delivery.json 里"
               u"写明这次没跑单测的原因。"
               % u"；".join(item.get("detail") or u""
                           for item in disabled_modules))
    elif changed and not commands:
        gap = (u"本次改动没有对应的测试文件 —— **不给全量跑法**"
               u"（`npm test` / `mvn test` 跑整个仓库那种）。"
               u"要么给这次改动补一个测试，要么在 review/delivery.json 里"
               u"写明这项证据的状态与理由。")
    elif not changed:
        gap = u"这个仓库本次没有改动文件 —— 没有要跑的东西。"

    return {
        "repoRoot": repo_root,
        "changedFiles": changed,
        "modules": module_list,
        "suggestedTests": suggested,
        "untested": untested,
        "commands": commands,
        "stack": stack,
        # **要不要扩大回归范围** —— 静态看不全依赖图，所以只是提示。
        "regressionHints": hints,
        "regressionScope": ("按改动模块跑（%s）" % "、".join(
            item["name"] for item in module_list)) if module_list else "",
        # **没有命令时的原因** —— 别让「没命令」看起来像「没跑」。
        "commandGap": gap,
        # **工程把测试关掉了** —— 有值就是「这次单测跑不了」。
        "testsDisabled": disabled_modules,
        # **JUnit 4 的发现能力** —— 缺 vintage engine 时 JUnit 4 会被
        # 静默跳过（「绿但 0 条」）。准备阶段就该看见。
        "junitDiscovery": junit_discovery,
    }


def _is_inside(child, parent):
    """``child`` 是不是在 ``parent`` 里面。"""
    if not child or not parent:
        return False
    child_path = os.path.normpath(os.path.abspath(child))
    parent_path = os.path.normpath(os.path.abspath(parent))
    if child_path == parent_path:
        return True
    return child_path.startswith(parent_path + os.sep)


def build_scope(feature_dir, backend_repo="", frontend_repo="",
                backend_files=None, frontend_files=None):
    """算前后端两个仓库的测试范围，落盘 ``review/test-scope.json``。

    返回 ``(scope, path)``；``path`` 为 ``None`` 表示没落盘（没地方可写）。

    **重算不清掉深度** —— 深度是用户选的，只有 ``prepare_test.py`` 盖章；
    这里整份覆盖 scope 时必须把已有的 ``depth`` 段带上，否则单独重算一次
    范围就把「深度」静默降回标准档。
    """
    scope = {"backend": None, "frontend": None, "targets": read_targets(feature_dir)}
    previous = read_scope(feature_dir)
    if isinstance(previous.get("depth"), dict):
        scope["depth"] = previous["depth"]

    if frontend_repo and backend_repo and _is_inside(frontend_repo, backend_repo):
        # 前端目录在后端仓库里 —— git 看到的是同一个仓库，
        # 单独再算一遍会把后端的改动重复算进前端。**不算第二次。**
        frontend_repo = ""

    if backend_repo and _is_dir(backend_repo):
        scope["backend"] = scope_for_repo(backend_repo, backend_files or [])
    if frontend_repo and _is_dir(frontend_repo):
        scope["frontend"] = scope_for_repo(frontend_repo, frontend_files or [])

    path = scope_path(feature_dir)
    try:
        from . import safewrite
        safewrite.atomic_write_json(path, scope)
    except Exception:
        return scope, None
    return scope, path


def _is_dir(path):
    """``os.path.isdir`` 的安全版 —— 路径有问题时不当成目录。"""
    if not path:
        return False
    try:
        return os.path.isdir(path)
    except Exception:
        return False


def _changed_files(repo_root):
    """仓库里本次改动的文件（相对路径）—— 删掉的文件不算（没有内容可测）。"""
    if not _is_dir(repo_root):
        return []
    try:
        from . import scan
        collected = scan.collect_files(repo_root)
        # ``scan._run_git`` 返回 ``(退出码, stdout)`` **二元组** —— 按三元组解包
        # 会抛 ValueError，被下面的 except 吞掉，结果永远算成「无改动文件」。
        # 这里按下标取，前两个位置对二元组/三元组都成立。
        git_result = scan._run_git(repo_root, ["rev-parse", "--show-toplevel"])
        code = git_result[0]
        top = git_result[1] if len(git_result) > 1 else ""
    except Exception:
        return []
    prefix = ""
    if code == 0 and top.strip():
        try:
            prefix = os.path.relpath(repo_root, top.strip()).replace("\\", "/")
            if prefix == ".":
                prefix = ""
        except Exception:
            prefix = ""
    files = []
    for item in collected or []:
        path = item.get("path")
        if not path:
            continue
        if prefix and path.startswith(prefix + "/"):
            path = path[len(prefix) + 1:]
        if item.get("status") == "deleted":
            continue
        files.append(path)
    return files


def compute_scope(feature_dir, backend_repo="", frontend_repo=""):
    """算范围并落盘 —— **前/后端各自扫自己的仓库**。

    返回 ``(scope, path)``；``path`` 为 ``None`` 表示没落盘。
    """
    return build_scope(feature_dir,
                       backend_repo=backend_repo,
                       frontend_repo=frontend_repo,
                       backend_files=_changed_files(backend_repo),
                       frontend_files=_changed_files(frontend_repo))


def read_scope(feature_dir):
    """读回算好的测试范围（报告用）。"""
    path = scope_path(feature_dir)
    if not os.path.isfile(path):
        return {}
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return {}
    try:
        payload = json.load(handle)
    except Exception:
        return {}
    finally:
        handle.close()
    return payload if isinstance(payload, dict) else {}


def summarize(scope):
    """把范围压成一句话（报告与提示里用）。"""
    if not scope:
        return ""
    parts = []
    for key, caption in (("backend", "后端"), ("frontend", "前端")):
        part = scope.get(key)
        if not part:
            continue
        modules = part.get("modules") or []
        tests = part.get("suggestedTests") or []
        untested = part.get("untested") or []
        text = "%s %d 个模块" % (caption, len(modules))
        if tests:
            text += "、%d 个对应测试" % len(tests)
        if untested:
            text += "、%d 处改动没有对应测试" % len(untested)
        hints = part.get("regressionHints") or []
        if hints:
            text += "、%d 个模块建议扩大回归" % len(hints)
        parts.append(text)
    return "；".join(parts)
