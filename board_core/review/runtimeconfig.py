# -*- coding: utf-8 -*-
"""**运行时生效配置** —— 「服务实际跑起来时用的那份配置」。

## 为什么要有它

上一轮实测踩到的坑不是「配置写错了」，而是**执行过程里没人按启动时
那份配置办事**：

- 造数时**猜**数据库的 host / port / database；
- 后续步骤（探针、端到端）**猜**服务的端口；
- 猜错的直接后果是「造 A 查 B」—— 数据写进去了、造数引擎自己 verify
  也过了（它查的就是 A 库），可页面查的是 B 库，页面必然是空的。

**根因**：插件此前把「后端仓库里的配置文件」当成「运行时生效的配置」，
但这两者**不是一回事**：

- 激活的 profile 可能来自**启动参数 / 环境变量**（不是配置文件里写死的）；
- 启动命令可能带**配置覆盖**（``--set spring.datasource.url=...``），
  覆盖优先级**高于配置文件**；
- 配置可能在**配置中心**，仓库里根本没有。

## 产出的事实

服务起好之后落一份 ``review/evidence/runtime-config.json``：

- ``profile`` —— **运行时**激活的 profile（启动参数 / 环境变量优先，
  配置文件里写死的次之）；
- ``port`` —— 服务**实际**监听的端口（来自插件的登记表，不是猜的）；
- ``datasources`` —— 按上述 profile + 覆盖算出来的**生效数据源**；
- ``configFiles`` —— 参与了计算的那些配置文件（可核对）。

**下游一律以它为准**：
:mod:`board_core.review.datasource` 的比对、造数目标的校验、
端到端与探针的端口，都读这份产物。

## 版本回归测试是**唯一**的例外

版本回归测试要起**两个**实例（旧的、新的），端口本来就要不同 ——
那是设计使然，不是「猜」。所以版本回归测试的两个实例**不写**这份产物，
也不参与「端口必须与启动配置一致」的校验。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import re

from . import datasource, launch_overrides, safewrite

#: 产物文件名（相对 feature 目录）
EVIDENCE_FILE = os.path.join("review", "evidence", "runtime-config.json")

#: 版本回归测试实例的服务名前缀 —— **这两个名字的实例不写运行时配置**
AB_SERVICE_PREFIXES = ("backend-ab-old", "backend-ab-new")

#: 常见的 profile 键 —— 命令行 / 环境变量 / 配置里都可能出现
_PROFILE_KEYS = ("spring.profiles.active", "spring.profiles.include")

#: ``--spring.profiles.active=dev`` / ``-Dspring.profiles.active=dev``
#:
#: **两种前缀都要认** —— ``--k=v`` 是应用参数（命令行参数通道），
#: ``-Dk=v`` 是系统属性通道；插件两条通道都可能用到。
_ACTIVE_PROFILE_RE = re.compile(
    r"(?:^|[\s\"'])(?:--|-D)?spring\.profiles\.active[=\s]+([^\s\"']+)")

#: 环境变量**名** —— ``SPRING_PROFILES_ACTIVE`` / ``SPRING_PROFILES_INCLUDE``
#:
#: **只匹配名字** —— 值在环境变量的值里，不在名字里。
_ENV_PROFILE_RE = re.compile(r"^SPRING_PROFILES_(ACTIVE|INCLUDE)$")

#: ``-Dspring-boot.run.profiles=dev`` —— **spring-boot 插件自己的 profile 通道**
#:
#: ``mvn spring-boot:run`` 激活 profile 有两个入口：
#:
#: - ``-Dspring-boot.run.profiles=dev`` —— 插件参数（``AbstractRunMojo`` 的
#:   ``@Parameter(property = "spring-boot.run.profiles")``，2.x / 3.x 都有）；
#: - ``--spring.profiles.active=dev`` —— 应用参数。
#:
#: **fork 与否都生效** —— 所以它是启动命令里最该被认出来的 profile 通道。
_PLUGIN_PROFILE_RE = re.compile(
    r"(?:^|[\s\"'])(?:-D)?spring-boot\.run\.profiles[=\s]+([^\s\"']+)")


def _text(value):
    if value is None:
        return u""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    return str(value)


def is_ab_service(name):
    """这个服务是不是 **版本回归测试实例** —— 是就不写运行时配置。"""
    text = _text(name).strip()
    return any(text.startswith(prefix) for prefix in AB_SERVICE_PREFIXES)


def is_backend_service(command):
    """这个启动命令是不是「**后端 Java 服务**」—— 是才落运行时配置。

    **为什么要分前后端** —— 运行时产物里带着端口。前端 dev server 的端口
    写进去，下游会拿它当后端端口去比对 → 报出一堆假冲突。

    判据用**启动方式**（Spring Boot / java -jar / java -cp），不用服务名 ——
    名字是调用方随便起的，靠不住。
    """
    return launch_overrides.classify(command) in (
        "spring-boot-mvn", "java-jar", "java-cp")


# ── 运行时 profile ──────────────────────────────────────────────────────


def profile_from_command(command):
    """启动命令里指定的激活 profile → ``[profile, ...]``。

    **启动参数是运行时事实** —— 比配置文件里写死的更权威
    （配置里写 ``dev``、启动时传 ``-Dspring.profiles.active=local``，
    生效的就是 ``local``）。
    """
    text = _text(command)
    if not text:
        return []
    found = []
    for match in _ACTIVE_PROFILE_RE.finditer(text):
        for item in re.split(r"[,\s]+", match.group(1)):
            value = item.strip()
            if value and value not in found:
                found.append(value)
    for match in _PLUGIN_PROFILE_RE.finditer(text):
        for item in re.split(r"[,\s]+", match.group(1)):
            value = item.strip()
            if value and value not in found:
                found.append(value)
    return found


def profile_from_env(environ=None):
    """环境变量里指定的激活 profile → ``[profile, ...]``。

    ``SPRING_PROFILES_ACTIVE=dev`` 是 Spring Boot 的标准入口。
    """
    environ = environ if environ is not None else os.environ
    found = []
    for name, value in environ.items():
        if not _ENV_PROFILE_RE.match(_text(name).strip()):
            continue
        for item in re.split(r"[,\s]+", _text(value)):
            text = item.strip()
            if text and text not in found:
                found.append(text)
    return found


def profile_from_overrides(overrides):
    """启动覆盖里指定的激活 profile → ``[profile, ...]``。

    ``--set spring.profiles.active=dev`` —— **覆盖优先级最高**，
    比启动参数还高（它是最后才生效的一层）。
    """
    found = []
    for item in overrides or []:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            continue
        key = _text(item[0]).strip()
        if key not in _PROFILE_KEYS:
            continue
        for value in re.split(r"[,\s]+", _text(item[1])):
            text = value.strip()
            if text and text not in found:
                found.append(text)
    return found


def resolve_profile(repo_root, command="", overrides=None, environ=None):
    """运行时激活的 profile → ``(profile列表, 来源说明)``。

    **优先级**（高 → 低）：

    1. **启动覆盖**（``--set spring.profiles.active=...``）；
    2. **启动参数**（``--spring.profiles.active=...``）；
    3. **环境变量**（``SPRING_PROFILES_ACTIVE=...``）；
    4. **配置文件里写死的**（``application.yml`` 的 ``spring.profiles.active``）。

    认不出来返回空列表 —— **不猜**。空列表意味着「只用基础配置」。
    """
    for profiles, source in (
            (profile_from_overrides(overrides), u"启动覆盖"),
            (profile_from_command(command), u"启动参数"),
            (profile_from_env(environ), u"环境变量")):
        if profiles:
            return profiles, source
    if repo_root:
        config_files = datasource.find_config_files(repo_root)
        merged = datasource._effective_config(config_files, profiles=[])
        raw = merged.get("spring.profiles.active")
        if raw:
            profiles = [item.strip() for item in re.split(r"[,\s]+", _text(raw))
                        if item.strip()]
            if profiles:
                return profiles, u"配置文件"
    return [], u"未声明"


# ── 生效数据源 ──────────────────────────────────────────────────────────


def effective_datasources(repo_root, profile=None, overrides=None):
    """按运行时 profile + 启动覆盖算出生效数据源。

    **启动覆盖优先于配置文件** —— 覆盖就是运行时事实。
    """
    sources = datasource.collect_backend_datasources(repo_root, profiles=profile)
    # **启动覆盖里直接给了 URL** —— 那是运行时真正连的库，
    # 配置文件里那份已经不作数了。
    overridden = {}
    for item in overrides or []:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            continue
        key = _text(item[0]).strip()
        value = _text(item[1]).strip()
        if not key.lower().endswith("url"):
            continue
        if not value.lower().startswith("jdbc:"):
            continue
        parsed = datasource.parse_jdbc_url(value)
        if not parsed:
            continue
        overridden[key] = {
            "key": key,
            "file": u"（启动覆盖）",
            "dialect": parsed["dialect"],
            "kind": datasource._KIND_DIALECTS.get(parsed["dialect"],
                                                 parsed["dialect"]),
            "host": parsed["host"],
            "port": parsed["port"],
            "database": parsed["database"],
            "resolved": parsed["resolved"],
            "overridden": True,
        }
    if overridden:
        # **被覆盖的键不再用配置文件里那份**。
        replaced = set(overridden.keys())
        sources = [item for item in sources if item.get("key") not in replaced]
        sources.extend(overridden.values())
    return sources


# ── 产物读写 ────────────────────────────────────────────────────────────


def _evidence_path(feature_dir):
    return os.path.join(feature_dir, EVIDENCE_FILE)


def read_runtime_config(feature_dir):
    """读运行时配置产物 —— 读不到返回空字典（不猜）。"""
    path = _evidence_path(feature_dir)
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return {}
    try:
        payload = json.load(handle)
    except Exception:
        return {}
    finally:
        try:
            handle.close()
        except Exception:
            pass
    return payload if isinstance(payload, dict) else {}


def build_payload(repo_root, command="", overrides=None, port=None,
                  service="backend", environ=None):
    """算出运行时生效配置 → 产物字典。"""
    profile, profile_source = resolve_profile(repo_root, command=command,
                                              overrides=overrides,
                                              environ=environ)
    sources = effective_datasources(repo_root, profile=profile,
                                    overrides=overrides)
    config_files = [item[0] for item in
                    datasource.find_config_files(repo_root)] if repo_root else []
    return {
        "schemaVersion": 1,
        "service": _text(service),
        "repoRoot": os.path.abspath(repo_root) if repo_root else u"",
        "profile": profile,
        "profileSource": profile_source,
        "port": port if port not in (None, "") else u"",
        "datasources": sources,
        "configFiles": config_files,
        "note": u"运行时生效配置 —— 造数与端口一律以本文件为准，"
                u"不要再按仓库配置文件猜",
    }


def write_runtime_config(feature_dir, payload):
    """写运行时配置产物 → 路径。"""
    path = _evidence_path(feature_dir)
    safewrite.atomic_write_json(path, payload)
    return path


def port_of(payload):
    """产物里的端口 → 字符串（认不出返回空串）。"""
    if not isinstance(payload, dict):
        return u""
    value = payload.get("port")
    if value in (None, ""):
        return u""
    return _text(value).strip()


def datasources_of(payload):
    """产物里的生效数据源 → 列表（没有就空列表）。"""
    if not isinstance(payload, dict):
        return []
    items = payload.get("datasources")
    return items if isinstance(items, list) else []


def profile_of(payload):
    """产物里的激活 profile → 列表。"""
    if not isinstance(payload, dict):
        return []
    items = payload.get("profile")
    return items if isinstance(items, list) else []


# ── 下游统一入口 ────────────────────────────────────────────────────────


def runtime_sources(feature_dir, repo_root=None):
    """**运行时生效的数据源** → ``(数据源列表, 来源说明)``。

    **优先读运行时产物**（``review/evidence/runtime-config.json``）——
    那是服务**实际**用的那份配置；产物里没有才回退到仓库配置文件
    （并把来源写清楚，告诉下游「这是回退来的，运行时没确认过」）。

    返回的列表每一项的形状与
    :func:`board_core.review.datasource.collect_backend_datasources` 一致
    （``key`` / ``file`` / ``dialect`` / ``kind`` / ``host`` / ``port`` /
    ``database`` / ``resolved``）—— 两边可以直接互换。
    """
    payload = read_runtime_config(feature_dir)
    sources = datasources_of(payload)
    if sources:
        return sources, u"运行时生效配置（review/evidence/runtime-config.json）"
    if repo_root:
        return (datasource.collect_backend_datasources(repo_root),
                u"后端仓库配置文件（**运行时产物缺失**，未按启动时的配置核对）")
    return [], u"未知"


def runtime_port(feature_dir):
    """运行时产物里的端口 → 字符串（没有产物 / 没有端口就是空串）。"""
    return port_of(read_runtime_config(feature_dir))


def runtime_service(feature_dir):
    """运行时产物里记录的服务名 → 字符串。"""
    payload = read_runtime_config(feature_dir)
    if not isinstance(payload, dict):
        return u""
    return _text(payload.get("service") or u"").strip()

