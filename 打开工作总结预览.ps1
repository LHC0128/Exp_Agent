<#
.SYNOPSIS
    一键启动工作总结 HTML 双向编辑预览。
.DESCRIPTION
    默认打开最新一期周报；已有同源预览服务时直接复用，不重复启动。
    关闭终端窗口或按 Ctrl+C 停止本次启动的服务。
.PARAMETER Date
    指定报告日期，格式为 YYYY-MM-DD。
.PARAMETER Slides
    打开指定日期或最新可用的组会演示稿。
.PARAMETER Source
    直接指定 Markdown 文件，优先于 Date 与 Slides。
.PARAMETER Port
    本地预览端口，默认 8765；端口被其他服务占用时可用此参数更换。
.PARAMETER NoOpen
    只启动服务，不自动打开浏览器。
.EXAMPLE
    .\打开工作总结预览.ps1
.EXAMPLE
    .\打开工作总结预览.ps1 -Date 2026-12-16
.EXAMPLE
    .\打开工作总结预览.ps1 -Slides
#>
[CmdletBinding()]
param(
    [string]$Date,
    [switch]$Slides,
    [string]$Source,
    [ValidateRange(1, 65535)]
    [int]$Port = 8765,
    [switch]$NoOpen
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepoRoot = [System.IO.Path]::GetFullPath($PSScriptRoot)
$ReportRoot = Join-Path $RepoRoot '工作总结'
$Python = Join-Path $RepoRoot 'agent_exp_env\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw "未找到日常解释器：$Python。请按仓库 README 准备 agent_exp_env。"
}

if ($Source) {
    $SourcePath = if ([System.IO.Path]::IsPathRooted($Source)) {
        [System.IO.Path]::GetFullPath($Source)
    }
    else {
        [System.IO.Path]::GetFullPath((Join-Path $RepoRoot $Source))
    }
    if ($Slides) {
        throw '-Source 与 -Slides 不能同时使用；请直接指定 slides.md 文件。'
    }
}
else {
    if ($Date -and $Date -notmatch '^\d{4}-\d{2}-\d{2}$') {
        throw '-Date 必须使用 YYYY-MM-DD 格式。'
    }

    $relativeCandidates = if ($Slides) {
        @('slides.md', 'build\slides.md')
    }
    else {
        @('main.md')
    }

    $reportDirectories = @(
        if ($Date) {
            $dateDirectory = Join-Path $ReportRoot $Date
            if (-not (Test-Path -LiteralPath $dateDirectory -PathType Container)) {
                throw "未找到报告目录：$dateDirectory"
            }
            $dateDirectory
        }
        else {
            Get-ChildItem -LiteralPath $ReportRoot -Directory |
                Where-Object { $_.Name -match '^\d{4}-\d{2}-\d{2}$' } |
                Sort-Object Name -Descending |
                ForEach-Object { $_.FullName }
        }
    )

    if ($reportDirectories.Count -eq 0) {
        throw "工作总结目录下没有找到可用的报告期数：$ReportRoot"
    }

    $SourcePath = $null
    foreach ($directory in $reportDirectories) {
        foreach ($relativePath in $relativeCandidates) {
            $candidate = Join-Path $directory $relativePath
            if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                $SourcePath = $candidate
                break
            }
        }
        if ($SourcePath) {
            break
        }
    }

    if (-not $SourcePath) {
        $expected = ($relativeCandidates | ForEach-Object { Join-Path $reportDirectories[0] $_ }) -join ' 或 '
        throw "未找到 Markdown 源文件：$expected"
    }
}

if (-not (Test-Path -LiteralPath $SourcePath -PathType Leaf)) {
    throw "未找到 Markdown 源文件：$SourcePath"
}
$SourcePath = [System.IO.Path]::GetFullPath($SourcePath)
$Url = "http://127.0.0.1:$Port/"

function Test-TcpPort {
    param([int]$TcpPort)

    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $client.Connect('127.0.0.1', $TcpPort)
        return $true
    }
    catch {
        return $false
    }
    finally {
        $client.Dispose()
    }
}

if (Test-TcpPort -TcpPort $Port) {
    try {
        $running = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/__api/source" -TimeoutSec 3
    }
    catch {
        throw "端口 $Port 已被其他服务占用。请用 -Port 指定其他端口，或先停止该服务。"
    }

    $sameSource = [string]::Equals([string]$running.path, $SourcePath, [System.StringComparison]::OrdinalIgnoreCase)
    if (-not $sameSource) {
        throw "端口 $Port 正在预览其他文件：$($running.path)。请用 -Port 指定其他端口。"
    }

    Write-Host "预览服务已在运行：$Url"
    Write-Host "源文件：$SourcePath"
    if (-not $NoOpen) {
        Start-Process $Url
    }
    return
}

Write-Host "正在启动工作总结预览..."
Write-Host "源文件：$SourcePath"
Write-Host "访问地址：$Url"
Write-Host '编辑后请按 Ctrl+Enter（HTML）或 Ctrl+S（Markdown）保存；按 Ctrl+C 停止服务。'

Push-Location -LiteralPath $RepoRoot
try {
    $arguments = @('-m', 'tools.report_builder', 'serve', $SourcePath, '--port', [string]$Port)
    if ($NoOpen) {
        $arguments += '--no-open'
    }
    & $Python @arguments
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) {
        throw "预览服务异常退出，退出码：$exitCode"
    }
}
finally {
    Pop-Location
}
