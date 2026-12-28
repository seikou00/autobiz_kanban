"""Adapted from code-simply. Only check explicit working files. No apply mode."""

from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4
import xml.etree.ElementTree as ET

TOOLS = Path(__file__).resolve().parents[1] / "java"
STYLE = "cmbcodestyle.eclipse.xml"


def file_pattern(path):
    # Maven splits on commas before Java Pattern.matches. Encode punctuation,
    # including backslashes and cmd.exe metacharacters, as literal code points.
    return re.sub(r"[^a-zA-Z0-9_/-]", lambda m: r"\x{%x}" % ord(m[0]), str(path))


def maven(pom, *args):
    root = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=pom.parent,
                                        text=True, encoding="utf-8").strip())
    wrapper = root / ("mvnw.cmd" if os.name == "nt" else "mvnw")
    executable = str(wrapper) if wrapper.is_file() else shutil.which("mvn")
    if not executable:
        raise ValueError("Maven or Maven wrapper required")
    return subprocess.run([executable, "-B", "-N", "-f", str(pom), *args], check=True, cwd=root,
                          encoding="utf-8", errors="replace", stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=180).stdout


def existing_plugin(pom, project):
    # Maven resolves parent inheritance, active profiles and plugin management.
    if (project.find("{*}parent") is not None or project.find("{*}profiles") is not None
            or project.find("{*}build/{*}pluginManagement") is not None
            or any(p.findtext("{*}artifactId") == "spotless-maven-plugin" and
                   not re.fullmatch(r"\d+\.\d+\.\d+", p.findtext("{*}version", ""))
                   for p in project.findall("{*}build/{*}plugins/{*}plugin"))):
        with TemporaryDirectory() as work:
            output = Path(work) / "effective.xml"
            maven(pom, "org.apache.maven.plugins:maven-help-plugin:3.4.0:effective-pom", f"-Doutput={output}")
            project = ET.parse(output).getroot()
            if project.tag.split("}")[-1] != "project":
                raise ValueError(f"Unexpected effective model for {pom}")
    for managed in project.findall("{*}build/{*}pluginManagement/{*}plugins/{*}plugin"):
        if (managed.findtext("{*}artifactId") == "spotless-maven-plugin" and
                managed.find(".//{*}filePatterns") is not None):
            raise ValueError("Managed filePatterns may override the task scope")
    for plugin in project.findall("{*}build/{*}plugins/{*}plugin"):
        if (plugin.findtext("{*}groupId") == "com.diffplug.spotless" and
                plugin.findtext("{*}artifactId") == "spotless-maven-plugin"):
            version = plugin.findtext("{*}version", "")
            match = re.fullmatch(r"(\d+)\.(\d+)\.\d+", version)
            if not match or tuple(map(int, match.groups())) < (1, 22):
                raise ValueError(f"Cannot guarantee spotlessFiles support for {version!r}")
            if plugin.find(".//{*}filePatterns") is not None:
                raise ValueError("Configured filePatterns may override the task scope")
            if plugin.find("{*}configuration/{*}java") is None:
                raise ValueError("Spotless has no Java configuration for spotless:check")
            return plugin
    return None


def temporary_model(project):
    namespace = project.tag[:-len("project")]
    if namespace:
        ET.register_namespace("", namespace[1:-1])
    node = project
    for tag in ("build", "plugins"):
        child = node.find(namespace + tag)
        node = child if child is not None else ET.SubElement(node, namespace + tag)
    plugin = ET.parse(TOOLS / "spotless.xml").getroot()
    node.append(plugin)
    return ET.tostring(project, encoding="utf-8", xml_declaration=True)


@contextmanager
def created_file(path, data):
    # Exclusive creation and identity/content checks protect concurrent edits.
    stream = path.open("xb")
    original = path.stat()
    complete = False
    try:
        with stream:
            stream.write(data)
        complete = True
        yield path
    finally:
        if path.is_symlink() or (path.exists() and not os.path.samestat(original, path.stat())):
            raise ValueError(f"Concurrent change preserved. Inspect {path}")
        current = path.read_bytes() if path.exists() else data
        if current != data and (complete or not data.startswith(current)):
            raise ValueError(f"Concurrent change preserved. Inspect {path}")
        path.unlink(missing_ok=True)


def filters(files):
    # Keep Windows batch invocations below cmd.exe's command length limit.
    batch = ""
    for pattern in map(file_pattern, files):
        if batch and len(batch) + len(pattern) >= 6000:
            yield batch
            batch = ""
        batch = f"{batch},{pattern}" if batch else pattern
    if batch:
        yield batch


def run_module(pom, files):
    if pom.is_symlink():
        raise ValueError(f"Refusing symlink POM: {pom}")
    project = ET.parse(pom).getroot()
    if project.tag.split("}")[-1] != "project":
        raise ValueError(f"Invalid Maven project: {pom}")
    plugin = existing_plugin(pom, project)
    if plugin is not None and any(node.text for node in plugin.findall(".//{*}ratchetFrom")):
        raise ValueError("Project ratchetFrom may exclude selected files")
    style = pom.with_name(STYLE)
    with ExitStack() as stack:
        needs_style = plugin is None or any(
            node.text in (str(style), style.as_posix(), STYLE, "${project.basedir}/" + STYLE)
            for node in plugin.findall(".//{*}eclipse/{*}file"))
        if needs_style and style.is_symlink():
            raise ValueError(f"Refusing linked formatter configuration: {style}")
        if needs_style and not style.exists():
            stack.enter_context(created_file(style, (TOOLS / STYLE).read_bytes()))
        if plugin is None:
            copy = pom.with_name(f".kanban-spotless-{uuid4().hex}.xml")
            pom = stack.enter_context(created_file(copy, temporary_model(project)))
        violations = []
        for patterns in filters(files):
            try:
                output = maven(pom, "spotless:check", "-DspotlessFiles=" + patterns)
            except subprocess.CalledProcessError as exc:
                if not exc.stdout or "had format violations" not in exc.stdout:
                    raise
                details = exc.stdout.split("had format violations", 1)[1].split("Run 'mvn", 1)[0]
                violations.append(details.lstrip(": \n")[:4000])
            else:
                if re.search(r"(?im)^.*(?:skipp(?:ing|ed).*spotless|spotless.*skipp(?:ing|ed)).*$", output):
                    raise ValueError("Maven reported a skipped check")
        return violations
