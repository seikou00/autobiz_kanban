# Bundled software

## Checkstyle

The package includes [Checkstyle 9.3](https://repo.maven.apache.org/maven2/com/puppycrawl/tools/checkstyle/9.3/) and its unmodified [runtime dependencies](java/SHA256SUMS). The launcher verifies each JAR against its SHA-256 checksum before a scan.

Checkstyle is distributed under the [LGPL 2.1](java/licenses/Checkstyle-LGPL-2.1.txt) or later. The [corresponding source](java/licenses/checkstyle-9.3-sources.jar) and [third-party notices](java/licenses/NOTICES.txt) are included.

## Integration

The code under `java_checks/` adapts code-simply's [Java tools at b7fd0bf](https://github.com/seikou00/autoDevDoc/tree/b7fd0bf/scripts), licensed under [Apache 2.0](java_checks/LICENSE). The plugin selects the current TASK’s changed Java files, runs Spotless apply before Checkstyle, and collects structured results. No skill installation is required.

Spotless runs through Maven or the project wrapper using the configured Maven repositories. Existing project configuration takes precedence. If the module has no active Spotless plugin, the hook adds Spotless 2.30.0 with Eclipse 4.19.0 to its POM and keeps the formatter configuration alongside it.
