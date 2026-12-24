# -*- coding: utf-8 -*-
"""通过被测项目已有的 JDBC 驱动执行造数，不查找或调用数据库命令行客户端。"""

import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile

from . import secrets

_SOURCE = os.path.join(os.path.dirname(__file__), "java", "JdbcDataClient.java")
_CACHE_ROOT = os.path.join(tempfile.gettempdir(), "autodev-jdbc-client")


def _tool(name):
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        candidate = os.path.join(java_home, "bin", name + (".exe" if os.name == "nt" else ""))
        if os.path.isfile(candidate):
            return candidate
    found = shutil.which(name)
    if not found:
        raise ValueError(u"未找到 JDK 的 %s，无法使用项目 JDBC 驱动" % name)
    return found


def available():
    """只有 java 与 javac 都不可用才跳过；驱动或连接问题不算缺少环境。"""
    try:
        _tool("java")
        _tool("javac")
        return True
    except ValueError:
        return False


def _command(project, wrapper, fallback):
    for name in wrapper:
        path = os.path.join(project, name)
        if os.path.isfile(path):
            return [path]
    found = shutil.which(fallback)
    return [found] if found else []


def _cache_key(project):
    files = []
    for name in ("pom.xml", "build.gradle", "build.gradle.kts", "gradle.lockfile",
                 "gradle.properties", "settings.gradle", "settings.gradle.kts"):
        path = os.path.join(project, name)
        if os.path.isfile(path):
            stat = os.stat(path)
            files.append("%s:%s:%s" % (name, stat.st_mtime_ns, stat.st_size))
    return hashlib.sha256(("\n".join(files)).encode("utf-8")).hexdigest()[:20]


def _maven_classpath(project, directory):
    command = _command(project, ("mvnw.cmd", "mvnw"), "mvn")
    if not command:
        return ""
    output = os.path.join(directory, "classpath.txt")
    argv = command + ["-o", "-q", "dependency:build-classpath",
                      "-Dmdep.outputFile=" + output, "-DincludeScope=runtime"]
    try:
        result = subprocess.run(argv, cwd=project, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode != 0 or not os.path.isfile(output):
        return ""
    with open(output, "r", encoding="utf-8") as handle:
        return handle.read().strip()


def _gradle_classpath(project, directory):
    command = _command(project, ("gradlew.bat", "gradlew"), "gradle")
    if not command:
        return ""
    script = os.path.join(directory, "classpath.init.gradle")
    with open(script, "w", encoding="utf-8") as handle:
        handle.write(
            "allprojects { afterEvaluate { if (plugins.hasPlugin('java')) { "
            "tasks.register('autodevJdbcClasspath') { doLast { "
            "println('AUTODEV_CP=' + sourceSets.main.runtimeClasspath.asPath) } } } } }\n")
    try:
        result = subprocess.run(command + ["--offline", "-q", "-I", script, "autodevJdbcClasspath"],
                                cwd=project, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=180, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode != 0:
        return ""
    text = result.stdout.decode("utf-8", "replace")
    for line in reversed(text.splitlines()):
        if line.startswith("AUTODEV_CP="):
            return line[len("AUTODEV_CP="):].strip()
    return ""


def project_classpath(project):
    """从项目构建结果取运行时依赖；离线解析，解析不到就失败。"""
    if not isinstance(project, str) or not os.path.isdir(project):
        raise ValueError(u"JDBC 目标缺少有效的 projectDir（被测项目目录）")
    key = _cache_key(project)
    directory = os.path.join(_CACHE_ROOT, "deps-" + hashlib.sha256(
        os.path.abspath(project).encode("utf-8")).hexdigest()[:12])
    os.makedirs(directory, exist_ok=True)
    marker = os.path.join(directory, key + ".cp")
    if os.path.isfile(marker):
        with open(marker, "r", encoding="utf-8") as handle:
            value = handle.read().strip()
        if value:
            return value
    value = _maven_classpath(project, directory)
    if not value:
        value = _gradle_classpath(project, directory)
    if not value:
        raise ValueError(u"未能从被测项目解析运行时依赖，请确认项目已离线解析 Maven/Gradle 依赖并声明 JDBC 驱动")
    temporary = marker + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(value)
    os.replace(temporary, marker)
    return value


def _client_directory():
    stat = os.stat(_SOURCE)
    key = hashlib.sha256(("%s:%s" % (stat.st_mtime_ns, stat.st_size)).encode("utf-8")).hexdigest()[:16]
    directory = os.path.join(_CACHE_ROOT, "client-" + key)
    if os.path.isfile(os.path.join(directory, "JdbcDataClient.class")):
        return directory
    os.makedirs(_CACHE_ROOT, exist_ok=True)
    temporary = tempfile.mkdtemp(prefix="compile-", dir=_CACHE_ROOT)
    try:
        result = subprocess.run([_tool("javac"), "-encoding", "UTF-8", "-d", temporary, _SOURCE],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=False)
        if result.returncode != 0:
            raise ValueError(u"JDBC 造数客户端编译失败")
        try:
            os.replace(temporary, directory)
        except OSError:
            if not os.path.isfile(os.path.join(directory, "JdbcDataClient.class")):
                raise ValueError(u"JDBC 造数客户端缓存失败") from None
    finally:
        if os.path.isdir(temporary):
            shutil.rmtree(temporary, ignore_errors=True)
    return directory


def _secret(text, label):
    return secrets.resolve_text(text, label)


def connection(target, dialect):
    project = target.get("projectDir") or os.environ.get("AUTODEV_JDBC_PROJECT") or os.getcwd()
    raw_url = target.get("jdbcUrl")
    if raw_url is not None:
        url = _secret(raw_url, u"JDBC URL")
        if not url.startswith("jdbc:"):
            raise ValueError(u"JDBC URL 必须以 jdbc: 开头")
    else:
        host = _secret(target.get("host"), u"数据库地址")
        user = _secret(target.get("user"), u"数据库用户")
        database = _secret(target.get("database"), u"数据库名")
        port = int(target.get("port"))
        prefix = {"mysql": "jdbc:mysql://", "clickhouse": "jdbc:clickhouse://"}[dialect]
        url = "%s%s:%d/%s" % (prefix, host, port, database)
    user = target.get("user")
    user = _secret(user, u"数据库用户") if user is not None else ""
    password = ""
    if target.get("passwordRef") is not None:
        password = secrets.resolve_ref(target["passwordRef"], u"数据库密码")
    return project, url, user, password


def execute(target, dialect, sql, params, timeout):
    project, url, user, password = connection(target, dialect)
    dependencies = project_classpath(project)
    client = _client_directory()
    classpath = client + os.pathsep + dependencies
    lines = [url, user, password, sql, str(max(1, int(timeout))), str(len(params))]
    for value in params:
        if value is None:
            kind, text = "n", ""
        elif isinstance(value, bool):
            kind, text = "b", "true" if value else "false"
        elif isinstance(value, int):
            kind, text = "i", str(value)
        elif isinstance(value, float):
            if not (float("-inf") < value < float("inf")):
                raise ValueError(u"SQL 浮点数必须是有限数值")
            kind, text = "d", repr(value)
        else:
            kind, text = "s", str(value)
        lines.append(kind + "\t" + base64.b64encode(text.encode("utf-8")).decode("ascii"))
    payload = "\n".join(base64.b64encode(line.encode("utf-8")).decode("ascii")
                        for line in lines[:4]) + "\n" + "\n".join(lines[4:]) + "\n"
    try:
        result = subprocess.run([_tool("java"), "-cp", classpath, "JdbcDataClient"],
                                input=payload.encode("utf-8"), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=timeout + 5, check=False)
    except subprocess.TimeoutExpired:
        raise ValueError(u"JDBC 操作超时") from None
    try:
        document = json.loads(result.stdout.decode("utf-8").strip())
    except Exception:
        raise ValueError(u"JDBC 客户端返回不合法") from None
    if "error" in document:
        raise ValueError(u"JDBC 操作失败（驱动拒绝连接或执行语句）")
    if "count" in document and isinstance(document["count"], int):
        return {"count": document["count"]}
    if "rows" not in document:
        raise ValueError(u"JDBC 客户端返回不合法")
    rows = []
    for encoded in document["rows"]:
        row = []
        for cell in encoded:
            if cell.get("t") == "n":
                row.append(None)
                continue
            value = base64.b64decode(cell["v"]).decode("utf-8")
            row.append(json.loads(value) if cell.get("t") == "j" else value)
        rows.append(row)
    return {"rows": rows}
