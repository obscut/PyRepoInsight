<#
.SYNOPSIS
    PyRepoInsight F09 一键启动（演示模式：Web + 后台 worker）。

.DESCRIPTION
    1. 检查虚拟环境与演示数据库（未就绪时提示先运行 setup.ps1）；
    2. 检查是否已由本脚本启动（重复启动不产生第二个 Web / worker）；
    3. 检查端口占用（被其他进程占用时只报告、不结束任何无关进程）；
    4. 清除 GITHUB_TOKEN / GH_TOKEN 后启动 pipeline_worker 与 runserver --noreload；
    5. 等待 http://127.0.0.1:<Port>/app/ 可用后输出访问地址与停止方式。

    配置固定为 config.demo_settings，数据全部位于 var/demo/。

.EXAMPLE
    .\scripts\start.ps1
    .\scripts\start.ps1 -Port 8080
#>
[CmdletBinding()]
param(
    [int]$Port = 8000,
    [int]$TimeoutSec = 40
)

$ErrorActionPreference = "Stop"
$Script:Stage = "init"

function Write-Stage([string]$name, [string]$message) {
    $Script:Stage = $name
    Write-Host ("[{0}] {1}" -f $name, $message)
}

function Stop-WithError([string]$message, [string]$hint = "") {
    Write-Host ""
    Write-Host ("[失败] 阶段: {0}" -f $Script:Stage) -ForegroundColor Red
    Write-Host ("[失败] 原因: {0}" -f $message) -ForegroundColor Red
    if ($hint) { Write-Host ("[恢复] {0}" -f $hint) -ForegroundColor Yellow }
    exit 1
}

function Get-CommandLine([int]$processId) {
    try {
        $p = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $processId) -ErrorAction Stop
        if ($p) { return [string]$p.CommandLine }
    } catch { }
    return ""
}

function Test-OwnedProcess([string]$statePath, [string]$marker) {
    if (-not (Test-Path -LiteralPath $statePath)) { return $null }
    try { $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { return $null }
    $proc = Get-Process -Id ([int]$state.pid) -ErrorAction SilentlyContinue
    if (-not $proc) { return $null }
    if ($proc.HasExited) { return $null }
    $startTicks = [int64]$state.start_ticks
    $delta = [Math]::Abs($proc.StartTime.ToUniversalTime().Ticks - $startTicks)
    if ($delta -gt 30000000) { return $null }          # 启动时间不符：PID 已被复用
    $cmdline = Get-CommandLine ([int]$state.pid)
    if ($cmdline -and ($cmdline -notmatch [regex]::Escape($marker))) { return $null }
    if ($cmdline -and ($cmdline -notmatch [regex]::Escape($state.root))) { return $null }
    return $state
}

function Remove-State([string]$statePath) {
    if (Test-Path -LiteralPath $statePath) { Remove-Item -LiteralPath $statePath -Force -ErrorAction SilentlyContinue }
}

function Get-PortOwner([int]$port) {
    try {
        $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction Stop | Select-Object -First 1
        if ($conn) { return [int]$conn.OwningProcess }
    } catch { }
    $listener = $null
    try {
        $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $port)
        $listener.Start()
        $listener.Stop()
        return $null
    } catch {
        return -1   # 端口被占用但无法确定占用者
    }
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

function Stop-OwnedTree($state) {
    $ids = Get-ProcessTreeIds ([int]$state.pid)
    [array]::Reverse($ids)
    foreach ($id in $ids) {
        try { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue } catch { }
    }
}

function Test-HttpOk([string]$url, [int]$timeoutMs = 2000) {
    try {
        $req = [System.Net.HttpWebRequest]::Create($url)
        try { $req.Proxy = $null } catch { }
        $req.Timeout = $timeoutMs
        $req.ReadWriteTimeout = $timeoutMs
        $resp = $req.GetResponse()
        $code = [int]$resp.StatusCode
        $resp.Close()
        return ($code -eq 200)
    } catch {
        return $false
    }
}

function Show-LogTail([string]$path, [int]$lines = 12) {
    if (Test-Path -LiteralPath $path) {
        Write-Host ("        --- {0} 末尾 ---" -f (Split-Path -Leaf $path)) -ForegroundColor DarkGray
        Get-Content -LiteralPath $path -Tail $lines -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host ("        " + $_) -ForegroundColor DarkGray }
    }
}

# 通过 scripts/demo_spawn.py 启动后台子进程：不继承当前标准输出句柄（避免上层管道被后台进程占住）
function Start-DemoChild([string]$logPath, [string]$errPath, [string[]]$childArgs) {
    $spawner = Join-Path $Root "scripts\demo_spawn.py"
    $all = @($spawner, "--cwd", $Root, "--log", $logPath, "--err", $errPath, "--") + $childArgs
    $raw = & $VenvPy @all
    $text = ($raw | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw ("后台进程启动器失败：{0}" -f $text) }
    $info = $text | ConvertFrom-Json
    return Get-Process -Id ([int]$info.pid) -ErrorAction Stop
}

$Root = Split-Path -Parent $PSScriptRoot
$VenvPy = Join-Path $Root ".venv\Scripts\python.exe"
$DemoDir = Join-Path $Root "var\demo"
$RuntimeDir = Join-Path $DemoDir "runtime"
$LogDir = Join-Path $DemoDir "logs"
$StateWeb = Join-Path $RuntimeDir "web.json"
$StateWorker = Join-Path $RuntimeDir "worker.json"

if ($Port -lt 1 -or $Port -gt 65535) { Stop-WithError ("端口不合法：{0}" -f $Port) "使用 1024-65535 之间的端口，如 .\scripts\start.ps1 -Port 8080" }

# ----------------------------------------------------------------------
# 1. 前置检查
# ----------------------------------------------------------------------
Write-Stage "precheck" "检查虚拟环境与演示数据库"
if (-not (Test-Path -LiteralPath $VenvPy)) {
    Stop-WithError "未找到虚拟环境 .venv\Scripts\python.exe" "请先运行: .\scripts\setup.ps1"
}
foreach ($dir in @($DemoDir, $RuntimeDir, $LogDir)) {
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
}
$env:DJANGO_SETTINGS_MODULE = "config.demo_settings"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
Remove-Item Env:GITHUB_TOKEN -ErrorAction SilentlyContinue
Remove-Item Env:GH_TOKEN -ErrorAction SilentlyContinue

Push-Location -LiteralPath $Root
try {
    $checkText = & $VenvPy scripts\demo_check.py 2>&1 | Out-String
    $checkExit = $LASTEXITCODE
} finally {
    Pop-Location
}
if ($checkExit -ne 0) {
    Stop-WithError ("演示环境未就绪：{0}" -f $checkText.Trim()) "请先运行: .\scripts\setup.ps1"
}

# ----------------------------------------------------------------------
# 2. 重复启动检查（不产生第二个 Web / worker）
# ----------------------------------------------------------------------
Write-Stage "state" "检查是否已在运行"
$webState = Test-OwnedProcess $StateWeb "runserver"
$workerState = Test-OwnedProcess $StateWorker "pipeline_worker"
if (-not $webState) { Remove-State $StateWeb }
if (-not $workerState) { Remove-State $StateWorker }

if ($webState) {
    if ([int]$webState.port -ne $Port) {
        Stop-WithError ("服务已在端口 {0} 运行（PID {1}），不能重复启动到端口 {2}" -f $webState.port, $webState.pid, $Port) "先执行 .\scripts\stop.ps1，或沿用端口 $($webState.port)"
    }
    Write-Host ("        已在运行：Web PID {0}，worker PID {1}" -f $webState.pid, $(if ($workerState) { $workerState.pid } else { "未运行" })) -ForegroundColor Yellow
    Write-Host ("  访问地址 : http://127.0.0.1:{0}/app/" -f $Port)
    Write-Host ("  停止服务 : .\scripts\stop.ps1")
    exit 0
}

# ----------------------------------------------------------------------
# 3. 端口占用检查（只报告，不结束无关进程）
# ----------------------------------------------------------------------
Write-Stage "port" ("检查端口 127.0.0.1:{0}" -f $Port)
$owner = Get-PortOwner $Port
if ($null -ne $owner) {
    if ($owner -gt 0) {
        $ownerName = ""
        try { $ownerName = (Get-Process -Id $owner -ErrorAction Stop).ProcessName } catch { }
        Stop-WithError ("端口 {0} 已被其他进程占用（PID {1}，{2}）；未结束该进程" -f $Port, $owner, $ownerName) "换一个端口启动: .\scripts\start.ps1 -Port 8080"
    }
    Stop-WithError ("端口 {0} 已被占用（无法确定占用进程）" -f $Port) "换一个端口启动: .\scripts\start.ps1 -Port 8080"
}

# ----------------------------------------------------------------------
# 4. 轮转日志，启动 worker 与 Web（禁止自动重载）
# ----------------------------------------------------------------------
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$started = @()
$workerPid = if ($workerState) { [int]$workerState.pid } else { 0 }
$webPid = 0
try {
    if (-not $workerState) {
        Write-Stage "worker" "启动后台 worker（pipeline_worker --interval 2）"
        $workerOut = Join-Path $LogDir "worker.log"
        $workerErr = Join-Path $LogDir "worker.err.log"
        if (Test-Path -LiteralPath $workerOut) { Move-Item -LiteralPath $workerOut -Destination (Join-Path $LogDir ("worker-{0}.log" -f $stamp)) -Force }
        if (Test-Path -LiteralPath $workerErr) { Move-Item -LiteralPath $workerErr -Destination (Join-Path $LogDir ("worker-err-{0}.log" -f $stamp)) -Force }
        $managePy = Join-Path $Root "manage.py"
        $wProc = Start-DemoChild $workerOut $workerErr @($VenvPy, $managePy, "pipeline_worker", "--interval", "2")
        Start-Sleep -Milliseconds 2000
        if ($wProc.HasExited) {
            Show-LogTail $workerErr
            throw ("worker 启动后立即退出（退出码 {0}）" -f $wProc.ExitCode)
        }
        $started += [pscustomobject]@{ Path = $StateWorker; Proc = $wProc; Marker = "pipeline_worker"; Port = 0 }
        $workerPid = [int]$wProc.Id
    } else {
        Write-Stage "worker" ("复用已运行的 worker（PID {0}）" -f $workerState.pid)
    }

    Write-Stage "web" ("启动 Django Web 服务 127.0.0.1:{0}（--noreload）" -f $Port)
    $webOut = Join-Path $LogDir "web.log"
    $webErr = Join-Path $LogDir "web.err.log"
    if (Test-Path -LiteralPath $webOut) { Move-Item -LiteralPath $webOut -Destination (Join-Path $LogDir ("web-{0}.log" -f $stamp)) -Force }
    if (Test-Path -LiteralPath $webErr) { Move-Item -LiteralPath $webErr -Destination (Join-Path $LogDir ("web-err-{0}.log" -f $stamp)) -Force }
    $wProc = Start-DemoChild $webOut $webErr @($VenvPy, $managePy, "runserver", ("127.0.0.1:{0}" -f $Port), "--noreload")
    $started += [pscustomobject]@{ Path = $StateWeb; Proc = $wProc; Marker = "runserver"; Port = $Port }
    $webPid = [int]$wProc.Id

    foreach ($item in $started) {
        $state = [ordered]@{
            pid = $item.Proc.Id
            started_utc = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
            start_ticks = $item.Proc.StartTime.ToUniversalTime().Ticks
            marker = $item.Marker
            port = $item.Port
            root = $Root
            settings = "config.demo_settings"
        }
        [IO.File]::WriteAllText($item.Path, ($state | ConvertTo-Json -Depth 4), (New-Object System.Text.UTF8Encoding($false)))
    }

    # ------------------------------------------------------------------
    # 5. 等待服务可用
    # ------------------------------------------------------------------
    Write-Stage "health" ("等待 http://127.0.0.1:{0}/app/ 就绪（最多 {1} 秒）" -f $Port, $TimeoutSec)
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        if ($wProc.HasExited) {
            Show-LogTail $webErr
            throw ("Web 服务启动后退出（退出码 {0}）" -f $wProc.ExitCode)
        }
        if (Test-HttpOk ("http://127.0.0.1:{0}/app/" -f $Port)) { $ready = $true; break }
        Start-Sleep -Milliseconds 700
    }
    if (-not $ready) {
        Show-LogTail $webErr
        throw ("等待 /app/ 就绪超时（{0} 秒）" -f $TimeoutSec)
    }
    if (-not (Test-HttpOk ("http://127.0.0.1:{0}/" -f $Port))) {
        Write-Host "        注意：旧版首页 / 未返回 200（不影响 /app/ 使用）" -ForegroundColor Yellow
    }
} catch {
    Write-Host ""
    Write-Host ("[失败] 阶段: {0}" -f $Script:Stage) -ForegroundColor Red
    Write-Host ("[失败] 原因: {0}" -f $_.Exception.Message) -ForegroundColor Red
    foreach ($item in $started) {
        try {
            $tree = Get-ProcessTreeIds ([int]$item.Proc.Id)
            [array]::Reverse($tree)
            foreach ($id in $tree) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
        } catch { }
        Remove-State $item.Path
    }
    if ($started.Count -gt 0) { Write-Host "[恢复] 已回收本次启动的进程，未影响其它进程。修复后重试 .\scripts\start.ps1" -ForegroundColor Yellow }
    exit 1
}

Write-Host ""
Write-Host "[完成] PyRepoInsight 已启动（演示模式）" -ForegroundColor Green
Write-Host ("  操作台   : http://127.0.0.1:{0}/app/" -f $Port)
Write-Host ("  旧版首页 : http://127.0.0.1:{0}/" -f $Port)
Write-Host ("  数据目录 : {0}" -f $DemoDir)
Write-Host ("  日志目录 : {0}" -f $LogDir)
Write-Host ("  Web PID  : {0}    Worker PID : {1}" -f $webPid, $workerPid)
Write-Host ("  停止服务 : .\scripts\stop.ps1")
exit 0