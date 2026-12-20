<#
.SYNOPSIS
    PyRepoInsight F09 首次安装（幂等，可重复执行）。

.DESCRIPTION
    步骤：检查环境 -> 检查 Python/Git -> 创建独立 .venv -> 安装 requirements.txt
    -> pip check 依赖完整性 -> Django 系统检查 -> 迁移演示库（config.demo_settings）
    -> 登记五套离线夹具 -> 验证安装结果。

    运行数据全部隔离在 var/demo/ 下，不读写开发库 qwerty.sqlite3。
    不修改系统 Python，不要求管理员权限，不写入任何用户/系统级环境变量。
    首次安装依赖可能需要联网（pip）；完成后浏览、比较、导出均可断网使用。

.EXAMPLE
    .\scripts\setup.ps1
    .\scripts\setup.ps1 -Python "C:\Python313\python.exe"

.NOTES
    若系统禁止执行未签名脚本，可用：
        powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
    （只对本次进程生效，不修改系统执行策略）
#>
[CmdletBinding()]
param(
    [string]$Python = ""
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
    Write-Host "[恢复] 修复后可直接重新执行: .\scripts\setup.ps1"
    exit 1
}

function Resolve-PythonCandidates([string]$explicit) {
    $specs = @()
    if ($explicit) { $specs += ,@($explicit) }
    elseif ($env:PYREPO_PYTHON) { $specs += ,@($env:PYREPO_PYTHON) }
    $specs += ,@("python")
    $specs += ,@("py", "-3.13")
    $specs += ,@("python3")
    $found = @()
    foreach ($spec in $specs) {
        $exe = $spec[0]
        $pre = @()
        if ($spec.Count -gt 1) { $pre = @($spec[1..($spec.Count - 1)]) }
        $cmd = Get-Command $exe -ErrorAction SilentlyContinue
        if (-not $cmd -and -not (Test-Path -LiteralPath $exe)) { continue }
        $verText = $null
        try {
            $rawVer = & $exe @pre -c "import sys;print('%d.%d.%d' % sys.version_info[:3])" 2>$null
            $code = $LASTEXITCODE
        } catch { continue }
        if ($code -ne 0 -or -not $rawVer) { continue }
        $verText = @($rawVer)[0].ToString().Trim()
        if ($verText -match '^(\d+)\.(\d+)\.(\d+)') {
            $found += [pscustomobject]@{
                Exe = $exe; PreArgs = $pre; Version = $verText
                Major = [int]$Matches[1]; Minor = [int]$Matches[2]
            }
        }
    }
    return $found
}

# ----------------------------------------------------------------------
# 1. 环境检查：定位项目根与写权限
# ----------------------------------------------------------------------
Write-Stage "env" "检查项目目录与写权限"
$Root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $Root "manage.py"))) {
    Stop-WithError "未找到 manage.py，脚本必须位于 <项目根>\scripts\ 下" "确认已完整解压源码包"
}
$DemoDir = Join-Path $Root "var\demo"
foreach ($sub in @("", "snapshots", "raw_payloads", "pipeline", "logs", "runtime")) {
    $dir = if ($sub) { Join-Path $DemoDir $sub } else { $DemoDir }
    try {
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    } catch {
        Stop-WithError ("目录不可写: {0}（{1}）" -f $dir, $_.Exception.Message) "请把源码包解压到当前用户有写权限的目录"
    }
}
$probe = Join-Path $DemoDir ("write-test-{0}.tmp" -f $PID)
try {
    [IO.File]::WriteAllText($probe, "ok")
    Remove-Item -LiteralPath $probe -Force
} catch {
    Stop-WithError "项目目录不可写，无法创建虚拟环境与运行数据" "请更换到有写权限的目录后重试"
}

# ----------------------------------------------------------------------
# 2. 检查 Python
# ----------------------------------------------------------------------
Write-Stage "python" "检查 Python（优先 3.13，最低 3.11）"
$candidates = Resolve-PythonCandidates $Python
$chosen = $candidates | Where-Object { $_.Major -eq 3 -and $_.Minor -ge 13 } | Select-Object -First 1
if (-not $chosen) {
    $chosen = $candidates | Where-Object { $_.Major -eq 3 -and $_.Minor -ge 11 } | Select-Object -First 1
    if ($chosen) { Write-Host ("        注意：当前 Python {0} 未在本项目 3.13 基线上验证" -f $chosen.Version) -ForegroundColor Yellow }
}
if (-not $chosen) {
    Stop-WithError "未找到可用的 Python 3.11+（推荐 3.13）" "安装 Python 3.13 并勾选 Add to PATH 后重试，或用 -Python 指定解释器路径"
}
Write-Host ("        Python {0} ({1})" -f $chosen.Version, $chosen.Exe)
$PythonExe = $chosen.Exe
$PythonPre = @($chosen.PreArgs)

# ----------------------------------------------------------------------
# 3. 检查 Git
# ----------------------------------------------------------------------
Write-Stage "git" "检查 Git"
$gitCmd = Get-Command git -ErrorAction SilentlyContinue
if (-not $gitCmd) {
    Stop-WithError "未找到 git 命令" "安装 Git 并加入 PATH 后重试（离线样例与历史功能需要 Git）"
}
$gitVersion = (& git --version 2>$null | Select-Object -First 1)
Write-Host ("        {0}" -f $gitVersion)

# ----------------------------------------------------------------------
# 4. 创建独立虚拟环境
# ----------------------------------------------------------------------
$VenvDir = Join-Path $Root ".venv"
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $VenvPy)) {
    Write-Stage "venv" "创建独立虚拟环境 .venv（不修改系统 Python）"
    & $PythonExe @PythonPre -m venv $VenvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $VenvPy)) {
        Stop-WithError "创建虚拟环境失败（python -m venv .venv）" "确认磁盘有足够空间；若 .venv 已损坏可删除后重试"
    }
} else {
    Write-Stage "venv" "复用已有虚拟环境 .venv"
}

# 子进程环境：演示配置 + 不继承用户 GitHub 令牌 + UTF-8 输出
$env:DJANGO_SETTINGS_MODULE = "config.demo_settings"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
Remove-Item Env:GITHUB_TOKEN -ErrorAction SilentlyContinue
Remove-Item Env:GH_TOKEN -ErrorAction SilentlyContinue

Push-Location -LiteralPath $Root
try {
    # ------------------------------------------------------------------
    # 5. 安装依赖（首次可能需要联网）
    # ------------------------------------------------------------------
    Write-Stage "deps" "安装依赖 requirements.txt（首次安装可能需要联网；已安装时幂等跳过）"
    & $VenvPy -m pip install --disable-pip-version-check -q -r "requirements.txt"
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError "pip 安装依赖失败" "检查网络或镜像源（如 pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple）后重试"
    }
    & $VenvPy -m pip check
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError "依赖完整性检查失败（pip check）" "执行 .\.venv\Scripts\python.exe -m pip list 查看冲突"
    }
    Write-Host "        pip check 通过"

    # ------------------------------------------------------------------
    # 6. Django 系统检查
    # ------------------------------------------------------------------
    Write-Stage "django-check" "Django 系统检查（config.demo_settings）"
    $checkOut = & $VenvPy manage.py check 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError ("Django check 未通过：{0}" -f $checkOut.Trim()) "查看上方输出定位问题"
    }
    Write-Host "        Django check: 0 issues"

    # ------------------------------------------------------------------
    # 7. 数据库迁移（仅演示库 var/demo/qwerty.sqlite3）
    # ------------------------------------------------------------------
    Write-Stage "migrate" "迁移演示数据库 var\demo\qwerty.sqlite3 到 0012"
    $migOut = & $VenvPy manage.py migrate --noinput 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError ("数据库迁移失败：{0}" -f $migOut.Trim()) "可删除 var\demo\qwerty.sqlite3 后重新执行 setup.ps1"
    }

    # ------------------------------------------------------------------
    # 8. 初始化五套离线样例（同输入不重复登记）
    # ------------------------------------------------------------------
    Write-Stage "fixtures" "登记五套离线样例（normal / normal-peer / empty / partial / gamma）"
    $fixtures = @("normal", "normal-peer", "empty", "partial", "gamma")
    $reusedCount = 0
    foreach ($name in $fixtures) {
        $out = & $VenvPy manage.py register_snapshot --fixture $name 2>&1 | Out-String
        if ($LASTEXITCODE -ne 0) {
            Stop-WithError ("登记夹具 {0} 失败：{1}" -f $name, $out.Trim()) "检查 tests\fixtures\v3 是否完整"
        }
        if ($out -match "reused:\s*true") { $reusedCount++ }
        Write-Host ("        {0}: {1}" -f $name, $(if ($out -match "reused:\s*true") { "已存在（复用）" } else { "新登记" }))
    }

    # ------------------------------------------------------------------
    # 9. 验证安装结果
    # ------------------------------------------------------------------
    Write-Stage "verify" "验证安装结果（迁移版本 + 夹具快照）"
    $verifyText = & $VenvPy scripts\demo_check.py 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError ("安装验证未通过：{0}" -f $verifyText.Trim()) "重新执行 setup.ps1，或删除 var\demo 后重试"
    }
    $verify = $verifyText | ConvertFrom-Json
    Write-Host ("        迁移: {0}  快照: {1} 个  数据库: {2}" -f $verify.latest_migration, $verify.snapshots.Count, $verify.database)
} finally {
    Pop-Location
}

Write-Host ""
Write-Host "[完成] 安装成功。" -ForegroundColor Green
Write-Host ("  数据目录 : {0}" -f $DemoDir)
Write-Host ("  启动服务 : .\scripts\start.ps1 -Port 8000")
Write-Host ("  访问地址 : http://127.0.0.1:8000/app/")
Write-Host ("  停止服务 : .\scripts\stop.ps1")
exit 0