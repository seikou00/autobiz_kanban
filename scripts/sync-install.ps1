<#
.SYNOPSIS
    把插件源码同步到宿主的安装副本，并（可选）重新打包分发 zip。

.DESCRIPTION
    这个插件有两个目录，角色不同：

      - 源码目录（本仓库）：你改的地方，也是打包 zip 的来源。
      - 安装副本（%USERPROFILE%\.cmbcoworkagent\plugins\AutoBizDevOps-Plugin-Lite）：
        宿主 CMBDevClaw **真正执行的就是这个目录** —— hook 命令写死成
        `python "<安装副本>\hooks\xxx.py"`。

    所以改源码不会自动生效：只改源码，宿主跑的还是旧代码；
    只改安装副本，下次打包重装又会被覆盖回退。这个脚本把这件事变成一条命令。

    同步范围（默认）：
      - 目录：board_core\、hooks\、skills\、scripts\、tests\、agents\、extended_tests\
      - 文件：plugin.json、board.json、README.md、inspect_state.py、.knowledge.lock

    **``agents\`` 必须同步** —— 看板节点的 ``runtimePolicy.subagentConfig.customSubagentFiles``
    指向这个目录里的子代理定义文件，宿主按它加载子代理。漏了它，
    子代理的内容改了也不生效（看板配置同步了、行为却还是旧的）。

    **不包含 sys\**（知识库，1181 个文件）：
    宿主会在安装副本里做知识同步，改动宿主自己写的文件会被覆盖。
    确实要把源码里的知识库推过去时，显式加 -IncludeKnowledge。

.PARAMETER Source
    源码目录。默认取本脚本所在仓库的根。

.PARAMETER Install
    安装副本目录。默认取 %USERPROFILE%\.cmbcoworkagent\plugins\AutoBizDevOps-Plugin-Lite。

.PARAMETER IncludeKnowledge
    连 sys\ 知识库一起同步（默认不同步）。

.PARAMETER Pack
    同步后重新生成 AutoBizDevOps-Plugin-Lite.zip（排除 .pyc / __pycache__ / .git / zip 自身）。

.PARAMETER Check
    只比对不写入：返回 1 表示两边有差异，用在 CI 或收工前确认。

.EXAMPLE
    pwsh -NoProfile -File scripts/sync-install.ps1
    同步源码到安装副本，并报告差异。

.EXAMPLE
    pwsh -NoProfile -File scripts/sync-install.ps1 -Check
    只检查两边是否一致（不写任何文件）。

.EXAMPLE
    pwsh -NoProfile -File scripts/sync-install.ps1 -Pack
    同步 + 重新打包分发 zip。
#>
[CmdletBinding()]
param(
    [string] $Source,
    [string] $Install,
    [switch] $IncludeKnowledge,
    [switch] $Pack,
    [switch] $Check
)

$ErrorActionPreference = 'Stop'

# ── 路径 ──────────────────────────────────────────────────────────────
if (-not $Source) {
    $Source = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
}
if (-not $Install) {
    $Install = Join-Path $env:USERPROFILE '.cmbcoworkagent\plugins\AutoBizDevOps-Plugin-Lite'
}
$Source = [System.IO.Path]::GetFullPath($Source)
$Install = [System.IO.Path]::GetFullPath($Install)

if (-not (Test-Path -LiteralPath $Source)) {
    Write-Error "源码目录不存在：$Source"
}
if (-not (Test-Path -LiteralPath $Install)) {
    Write-Error "安装副本不存在：$Install（先在宿主里装一次插件）"
}

# ── 同步范围 ──────────────────────────────────────────────────────────
$SyncDirs = @('board_core', 'hooks', 'skills', 'scripts', 'tests', 'agents', 'extended_tests')
$SyncFiles = @('plugin.json', 'board.json', 'README.md', 'inspect_state.py', '.knowledge.lock')
if ($IncludeKnowledge) {
    $SyncDirs += 'sys'
}

$zipName = 'AutoBizDevOps-Plugin-Lite.zip'

# ── 小工具 ────────────────────────────────────────────────────────────
function Get-RelativeFiles {
    # 列出目录下的文件（相对路径），排除字节码与版本库目录
    param([string] $Root)
    $result = @()
    foreach ($dir in $SyncDirs) {
        $full = Join-Path $Root $dir
        if (-not (Test-Path -LiteralPath $full)) { continue }
        $result += Get-ChildItem -LiteralPath $full -Recurse -File -Force |
            Where-Object {
                $_.FullName -notmatch '\\(__pycache__|\.git)\\' -and
                $_.Extension -ne '.pyc'
            } |
            ForEach-Object { $_.FullName.Substring($Root.Length + 1) }
    }
    foreach ($file in $SyncFiles) {
        if (Test-Path -LiteralPath (Join-Path $Root $file)) {
            $result += $file
        }
    }
    return $result
}

function Get-Hash {
    param([string] $Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
}

function Get-PackageFiles {
    # 打包口径：**整个源码目录**（含 sys\ 知识库），
    # 只排除字节码、版本库目录和 zip 自身 —— 与同步口径不是一回事。
    param([string] $Root)
    return @(Get-ChildItem -LiteralPath $Root -Recurse -File -Force |
        Where-Object {
            $_.FullName -notmatch '\\(__pycache__|\.git)\\' -and
            $_.Extension -ne '.pyc' -and
            $_.Name -ne $zipName
        } |
        ForEach-Object { $_.FullName.Substring($Root.Length + 1) })
}

# ── 1. 写入（-Check 时跳过）──────────────────────────────────────────
if (-not $Check) {
    foreach ($dir in $SyncDirs) {
        $from = Join-Path $Source $dir
        if (-not (Test-Path -LiteralPath $from)) { continue }
        Copy-Item -LiteralPath $from -Destination $Install -Recurse -Force
    }
    foreach ($file in $SyncFiles) {
        $from = Join-Path $Source $file
        if (Test-Path -LiteralPath $from) {
            Copy-Item -LiteralPath $from -Destination (Join-Path $Install $file) -Force
        }
    }
    # 字节码不跟着走：py2 会在下次运行时自己重新生成
    Get-ChildItem -LiteralPath $Install -Recurse -Filter '*.pyc' -File -Force -ErrorAction SilentlyContinue |
        Remove-Item -Force -ErrorAction SilentlyContinue
}

# ── 2. 比对 ──────────────────────────────────────────────────────────
$sourceFiles = Get-RelativeFiles -Root $Source
$installFiles = Get-RelativeFiles -Root $Install

$rows = @()
$missing = @()
$mismatch = @()
$extra = @()

foreach ($rel in $sourceFiles) {
    $a = Join-Path $Source $rel
    $b = Join-Path $Install $rel
    if (-not (Test-Path -LiteralPath $b)) {
        $missing += $rel
        $rows += [pscustomobject]@{ 状态 = '缺失'; 文件 = $rel }
        continue
    }
    if ((Get-Hash $a) -ne (Get-Hash $b)) {
        $mismatch += $rel
        $rows += [pscustomobject]@{ 状态 = '不一致'; 文件 = $rel }
        continue
    }
    $rows += [pscustomobject]@{ 状态 = '一致'; 文件 = $rel }
}

foreach ($rel in $installFiles) {
    if ($sourceFiles -notcontains $rel) {
        $extra += $rel
    }
}

$rows | Format-Table -AutoSize | Out-String | Write-Output

Write-Output "源码：$Source"
Write-Output "安装：$Install"
Write-Output ("一致 {0} 个 / 不一致 {1} 个 / 缺失 {2} 个 / 安装副本多出 {3} 个" -f `
        @($rows | Where-Object { $_.状态 -eq '一致' }).Count,
        $mismatch.Count, $missing.Count, $extra.Count)

# ── 3. 打包（可选）───────────────────────────────────────────────────
if ($Pack -and -not $Check) {
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem

    $zipPath = Join-Path $Source $zipName
    $tmpZip = Join-Path $env:TEMP ("{0}.new" -f $zipName)
    if (Test-Path -LiteralPath $tmpZip) { Remove-Item -LiteralPath $tmpZip -Force }

    $archive = [System.IO.Compression.ZipFile]::Open($tmpZip, [System.IO.Compression.ZipArchiveMode]::Create)
    try {
        $packageFiles = Get-PackageFiles -Root $Source
        # 目录条目也写一份（和原来的包结构一致）：有些解压器靠它建目录，
        # 空目录也才不会在解包时丢失。
        $dirs = @{}
        foreach ($rel in $packageFiles) {
            $parts = $rel -split '\\'
            for ($i = 1; $i -lt $parts.Count; $i++) {
                $dirs[($parts[0..($i - 1)] -join '/') + '/'] = $true
            }
        }
        foreach ($dir in ($dirs.Keys | Sort-Object)) {
            $archive.CreateEntry($dir) | Out-Null
        }
        foreach ($rel in $packageFiles) {
            # 打包只收插件自身的内容，不含 zip 自身与版本库
            $entryName = $rel -replace '\\', '/'
            [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $archive, (Join-Path $Source $rel), $entryName,
                [System.IO.Compression.CompressionLevel]::Optimal) | Out-Null
        }
    }
    finally {
        $archive.Dispose()
    }
    Move-Item -LiteralPath $tmpZip -Destination $zipPath -Force
    Write-Output ("已重新打包：{0}（{1} 个文件 + {2} 个目录条目）" -f `
            $zipPath, $packageFiles.Count, $dirs.Count)
}

# ── 4. 结论 ──────────────────────────────────────────────────────────
if ($mismatch.Count -gt 0 -or $missing.Count -gt 0) {
    Write-Output "结论：两边不一致，需要重新同步。"
    exit 1
}
if ($extra.Count -gt 0) {
    Write-Output ("提示：安装副本多出 {0} 个文件（不在同步范围内，属正常）。" -f $extra.Count)
}
Write-Output "结论：两边一致。"
exit 0
