"""Adapted from code-simply. Return structured findings for the supplied sources."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

TOOLS = Path(__file__).resolve().parents[1] / "java"


def libraries():
    jars = []
    for row in (TOOLS / "SHA256SUMS").read_text(encoding="ascii").splitlines():
        checksum, name = row.split()
        jar = TOOLS / name
        if hashlib.sha256(jar.read_bytes()).hexdigest() != checksum:
            raise ValueError(f"Checksum mismatch for {name}")
        jars.append(jar)
    if not jars:
        raise ValueError("Missing Checkstyle libraries")
    return jars


def checkstyle(files: dict[str, Path | bytes]):
    home = os.environ.get("JAVA_HOME")
    binary = Path(home, "bin", "java.exe" if os.name == "nt" else "java") if home else None
    if not binary or not binary.is_file():
        binary = shutil.which("java")
    if not binary:
        raise ValueError("Java runtime missing. Set JAVA_HOME or add Java to PATH.")
    classpath = os.pathsep.join(map(str, libraries()))
    with TemporaryDirectory() as tmp:
        # Keep the Windows command short and isolate the scanner from project configuration.
        # These rules do not use filenames. Numeric copies also avoid encoding and path limits.
        folder = Path(tmp).resolve()
        (folder / "src").mkdir()
        paths, gaps = {}, []
        for index, (name, source) in enumerate(files.items()):
            path = folder / "src" / f"{index}.java"
            try:
                data = source.read_bytes() if isinstance(source, Path) else source
                data = data.removeprefix(b"\xef\xbb\xbf")
                data.decode("utf-8")  # Checkstyle silently replaces malformed bytes.
            except (OSError, UnicodeDecodeError) as error:
                gaps.append(f"{name}: {error}")
                continue
            path.write_bytes(data)
            paths[path] = name
        if not paths:
            raise ValueError("\n".join(gaps))
        result = subprocess.run([binary, "-Dfile.encoding=UTF-8", "-Duser.language=en", "-cp", classpath,
                                 "com.puppycrawl.tools.checkstyle.Main", "-c", TOOLS / "checkstyle.xml",
                                 "-f", "xml", "src"], cwd=folder, capture_output=True, timeout=120)
        if not result.stdout:
            raise ValueError(f"Checkstyle exited {result.returncode}: {result.stderr.decode(errors='replace')[:500]}")
        report = ET.fromstring(result.stdout)
        hits = []
        for file in report.findall("file"):
            copy = Path(file.attrib["name"])
            name = paths.pop(copy)
            for error in file.findall("error"):
                row = error.attrib
                # The profile emits warnings only. Errors include parser failures.
                if row["severity"] != "warning":
                    message = row["message"].splitlines()[0].replace(str(copy), name)
                    gaps.append(f"{name}: {message}")
                    continue
                rule = row["source"].split(".")[-1].removesuffix("Check")
                hits.append((name, int(row["line"]), int(row.get("column", 1)), rule, row["message"]))
        gaps.extend(f"{name}: missing file report" for name in paths.values())
        if result.returncode and not gaps:
            raise ValueError(f"Unexpected Checkstyle exit {result.returncode}")
        return report.attrib["version"], sorted(hits), gaps
