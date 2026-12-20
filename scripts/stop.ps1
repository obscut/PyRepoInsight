<#
.SYNOPSIS
    PyRepoInsight F09 停止服务（只结束由 start.ps1 启动并登记在 var/demo/runtime 的进程）。

.DESCRIPTION
    对 var/demo/runtime/web.json 与 worker.json 中记录的 PID 逐个校验：
    进程存在、启动时间一致、命令行包含本项目的 manage.py 与对应入口标记，才结束该进程树；
    校验不通过（PID 被系统复用、命令不符）时不结束，只清理过期状态文件。
    重复执行安全：未运行时直接返回 0。

.EXAMPLE
    .\scripts\stop.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

function Get-CommandLine([int]$processId) {
    try {
        $p = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $processId) -ErrorAction Stop
        if ($p) { return [string]$p.CommandLine }
    } catch { }
    return ""
}

function Get-ProcessTreeIds([int]$parentId) {
    $ids = @($parentId)
    $queue = @($parentId)
    while ($queue.Count -gt 0) {
        $cur = $queue[0]
        if ($queue.Count -gt 1) { $queue = @($queue[1..($queue.Count - 1)]) } else { $queue = @() }
        $kids = @()
        try { $kids = @(Get-CimInstance Win32_Process -Filter ("ParentProcessId={0}" -f $cur) -ErrorAction Stop | ForEach-Object { [int]$_.ProcessId }) } catch { }
        foreach ($kid in $kids) {
            if ($ids -notcontains $kid) { $ids += $kid; $queue += $kid }
        }
    }
    return $ids
}

$Root = Split-Path -Parent $PSScriptRoot
$RuntimeDir = Join-Path $Root "var\demo\runtime"
$targets = @(
    @{ Path = (Join-Path $RuntimeDir "web.json"); Label = "Web"; Marker = "runserver" },
    @{ Path = (Join-Path $RuntimeDir "worker.json"); Label = "worker"; Marker = "pipeline_worker" }
)

$stopped = 0
$failed = 0
foreach ($t in $targets) {
    if (-not (Test-Path -LiteralPath $t.Path)) {
        Write-Host ("[{0}] 未运行（无状态文件）" -f $t.Label)
        continue
    }
    $state = $null
    try { $state = Get-Content -LiteralPath $t.Path -Raw -Encoding UTF8 | ConvertFrom-Json } catch { }
    if (-not $state) {
        Remove-Item -LiteralPath $t.Path -Force -ErrorAction SilentlyContinue
        Write-Host ("[{0}] 状态文件损坏，已清理" -f $t.Label) -ForegroundColor Yellow
        continue
    }
    $proc = Get-Process -Id ([int]$state.pid) -ErrorAction SilentlyContinue
    if (-not $proc -or $proc.HasExited) {
        Remove-Item -LiteralPath $t.Path -Force -ErrorAction SilentlyContinue
        Write-Host ("[{0}] 进程已不在（PID {1}），已清理过期状态" -f $t.Label, $state.pid)
        continue
    }
    $delta = [Math]::Abs($proc.StartTime.ToUniversalTime().Ticks - [int64]$state.start_ticks)
    $cmdline = Get-CommandLine ([int]$state.pid)
    $owned = ($delta -le 30000000)
    if ($owned -and $cmdline) {
        $owned = ($cmdline -match [regex]::Escape($t.Marker)) -and ($cmdline -match [regex]::Escape([string]$state.root))
    }
    if (-not $owned) {
        Remove-Item -LiteralPath $t.Path -Force -ErrorAction SilentlyContinue
        Write-Host ("[{0}] PID {1} 已不属于本服务（启动时间或命令行不符），未结束该进程，仅清理状态" -f $t.Label, $state.pid) -ForegroundColor Yellow
        continue
    }
    $ids = Get-ProcessTreeIds ([int]$state.pid)
    [array]::Reverse($ids)
    foreach ($id in $ids) {
        try { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue } catch { }
    }
    $deadline = (Get-Date).AddSeconds(6)
    while ((Get-Date) -lt $deadline) {
        $still = @($ids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
        if ($still.Count -eq 0) { break }
        Start-Sleep -Milliseconds 300
    }
    $still = @($ids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
    if ($still.Count -eq 0) {
        Remove-Item -LiteralPath $t.Path -Force -ErrorAction SilentlyContinue
        $stopped++
        Write-Host ("[{0}] 已停止（PID {1}，含子进程 {2} 个）" -f $t.Label, $state.pid, [Math]::Max(0, $ids.Count - 1))
    } else {
        $failed++
        Write-Host ("[{0}] 停止失败，仍存活 PID: {1}" -f $t.Label, ($still -join ", ")) -ForegroundColor Red
    }
}

Write-Host ""
if ($failed -gt 0) {
    Write-Host ("[失败] 有 {0} 个进程未能停止；状态文件保留，可重试 .\scripts\stop.ps1" -f $failed) -ForegroundColor Red
    exit 1
}
if ($stopped -eq 0) {
    Write-Host "[完成] 服务未在运行（无需停止）。" -ForegroundColor Green
} else {
    Write-Host ("[完成] 已停止 {0} 个进程；已登记快照与下载包保留在 var\demo\ 中。" -f $stopped) -ForegroundColor Green
}
exit 0