"""Persist missing Spotless configuration and check only the selected Java files."""

import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory
from xml.parsers import expat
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
            or any(p.findtext("{*}artifactId", "").strip() == "spotless-maven-plugin" and
                   not re.fullmatch(r"\d+\.\d+\.\d+", p.findtext("{*}version", ""))
                   for p in project.findall("{*}build/{*}plugins/{*}plugin"))):
        with TemporaryDirectory() as work:
            output = Path(work) / "effective.xml"
            maven(pom, "org.apache.maven.plugins:maven-help-plugin:3.4.0:effective-pom", f"-Doutput={output}")
            project = ET.parse(output).getroot()
            if project.tag.split("}")[-1] != "project":
                raise ValueError(f"Unexpected effective model for {pom}")
    for managed in project.findall("{*}build/{*}pluginManagement/{*}plugins/{*}plugin"):
        if (managed.findtext("{*}artifactId", "").strip() == "spotless-maven-plugin" and
                managed.find(".//{*}filePatterns") is not None):
            raise ValueError("Managed filePatterns may override the task scope")
    for plugin in project.findall("{*}build/{*}plugins/{*}plugin"):
        if (plugin.findtext("{*}groupId", "").strip() == "com.diffplug.spotless" and
                plugin.findtext("{*}artifactId", "").strip() == "spotless-maven-plugin"):
            version = plugin.findtext("{*}version", "").strip()
            match = re.fullmatch(r"(\d+)\.(\d+)\.\d+", version)
            if not match or tuple(map(int, match.groups())) < (1, 22):
                raise ValueError(f"Cannot guarantee spotlessFiles support for {version!r}")
            if plugin.find(".//{*}filePatterns") is not None:
                raise ValueError("Configured filePatterns may override the task scope")
            if plugin.find("{*}configuration/{*}java") is None:
                raise ValueError("Spotless has no Java configuration for spotless:check")
            return plugin
    return None


def insert_plugin(original):
    """Splice into the direct project/build/plugins section without reserializing the POM."""
    route = ["project", "build", "plugins"]
    parser = expat.ParserCreate()
    stack = []
    sections = {}

    def start(name, _attrs):
        stack.append(name.split(":")[-1])
        if stack == route[:len(stack)]:
            sections[len(stack)] = (name, parser.CurrentByteIndex)

    def end(name):
        if stack == route[:len(stack)]:
            sections[len(stack)] += (parser.CurrentByteIndex,)
        stack.pop()

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.Parse(original, True)
    depth = max(sections)
    name, start_pos, end_pos = sections[depth]
    if b"\0" in original:
        raise ValueError("Cannot safely insert Spotless into a multi-byte XML encoding")

    # Reuse the surrounding indentation, newline convention and XML prefix.
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    match = re.search(rb"\n([ \t]+)<", original)
    unit = match[1] if match else b"    "
    indent = original[:start_pos].rsplit(b"\n", 1)[-1]
    if indent.strip():
        indent = unit * (depth - 1)
    fragment = ET.parse(TOOLS / "spotless.xml").getroot()
    for tag in reversed(route[depth:]):
        wrapper = ET.Element(tag)
        wrapper.append(fragment)
        fragment = wrapper
    prefix = name.rpartition(":")[0]
    if prefix:
        for node in fragment.iter():
            node.tag = prefix + ":" + node.tag
    ET.indent(fragment, space=unit.decode("ascii"))
    block = newline.join(indent + unit + line for line in ET.tostring(fragment, encoding="utf-8").splitlines())
    closing = b"</" + name.encode("utf-8") + b">"
    if original.startswith(closing[:-1], end_pos):
        # Keep the original closing tag and any indentation already on its line.
        line_start = original.rfind(b"\n", 0, end_pos) + 1
        if not original[line_start:end_pos].strip():
            updated = original[:line_start] + block + newline + original[line_start:]
        else:
            updated = original[:end_pos] + newline + block + newline + indent + original[end_pos:]
    elif original[end_pos - 2:end_pos] == b"/>":
        opening = original[:end_pos - 2].rstrip() + b">"
        updated = opening + newline + block + newline + indent + closing + original[end_pos:]
    else:
        raise ValueError("Cannot locate the POM insertion point")
    ET.fromstring(updated)
    return updated


def verify_pom(pom, original):
    if pom.is_symlink() or pom.read_bytes() != original:
        raise ValueError(f"Concurrent change preserved. Inspect {pom}")


def persist_pom(pom, original, updated):
    # Publish a complete file and preserve edits made during effective-POM resolution.
    tmp = NamedTemporaryFile(dir=pom.parent, delete=False)
    staged = Path(tmp.name)
    try:
        with tmp:
            tmp.write(updated)
        shutil.copymode(pom, staged)
        verify_pom(pom, original)
        os.replace(staged, pom)
    finally:
        staged.unlink(missing_ok=True)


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
    if not files:
        return []
    original = pom.read_bytes()
    project = ET.fromstring(original)
    if project.tag.split("}")[-1] != "project":
        raise ValueError(f"Invalid Maven project: {pom}")
    plugin = existing_plugin(pom, project)
    if plugin is not None and any(node.text for node in plugin.findall(".//{*}ratchetFrom")):
        raise ValueError("Project ratchetFrom may exclude selected files")
    style = pom.with_name(STYLE)
    needs_style = plugin is None or any(
        (node.text or "").strip() in (str(style), style.as_posix(), STYLE, "${project.basedir}/" + STYLE)
        for node in plugin.findall(".//{*}eclipse/{*}file"))
    if needs_style and (style.is_symlink() or (style.exists() and not style.is_file())):
        raise ValueError(f"Invalid formatter configuration path: {style}")
    updated = insert_plugin(original) if plugin is None else None
    if needs_style and not style.exists():
        verify_pom(pom, original)
        contents = (TOOLS / STYLE).read_bytes()
        with style.open("xb") as stream:
            stream.write(contents)
    if updated is not None:
        persist_pom(pom, original, updated)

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
