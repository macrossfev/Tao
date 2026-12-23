# studio.ps1 - AI 工作台（Windows 本地版）安装/启动/停止/卸载。
# 由 install.bat / start.bat / stop.bat / uninstall.bat 调用，子命令见 param。
# 镜像名里的版本占位符（双下划线 VERSION 标记）由 scripts/export_windows.sh 组包时替换为仓库 VERSION（源文件里恰好出现一次）。
# 按 Windows PowerShell 5.1 语法写；外部命令不写 2>&1，调用后检查 $LASTEXITCODE。

param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("install", "start", "stop", "uninstall", "prereq")]
    [string]$Command
)

$ImageName = "__PRODUCT_IMAGE__:__VERSION__"
$ContainerName = "__PRODUCT_IMAGE__"
$AppUrl = "http://localhost:8410"
$Version = $ImageName.Split(":")[1]
$ImageTar = Join-Path (Join-Path $PSScriptRoot "image") ("__PRODUCT_IMAGE__-" + $Version + ".tar.gz")
$SumsFile = Join-Path $PSScriptRoot "SHA256SUMS"
$ShortcutName = "AI 工作台.lnk"

# 前置件（Docker Desktop 与 WSL 的离线安装程序）。README 三十六。
# prereq/ 里放两个安装包，SHA256SUMS 里记它们各自的 sha256。
$PrereqDir = Join-Path $PSScriptRoot "prereq"
$PrereqRelDir = "prereq"
$WslMsiName = "wsl.3.0.5.0.x64.msi"
$DockerInstallerName = "Docker Desktop Installer.exe"
$MinWslVersion = "2.1.5"

# docker run 的参数（镜像名在调用处展开在数组之后）。
# 对账基线：DRY_RUN=1 bash scripts/run_product.sh up——windows/selfcheck.py 逐个参数比对，两边要一起改。
# STUDIO_AUTH_REQUIRED=0＝不设登录口令（本地版默认，工作台只开在本机；ZT 2026-12-06 定）。
$RunArgs = @(
    "run", "-d",
    "--name", "__PRODUCT_IMAGE__",
    "-p", "127.0.0.1:8410:8410",
    "--cap-drop", "ALL",
    "--security-opt", "no-new-privileges:true",
    "-e", "TZ=Asia/Shanghai",
    "-e", "STUDIO_AUTH_REQUIRED=0",
    "-v", "__VOLUME_PREFIX__-share:/share",
    "-v", "__VOLUME_PREFIX__-runtime:/app/runtime",
    "-v", "__VOLUME_PREFIX__-data:/app/data",
    "-v", "__VOLUME_PREFIX__-workspace:/app/workspace"
)

function Fail([string]$Message) {
    Write-Host ("[失败] " + $Message)
    exit 1
}

function Test-DockerEngine {
    $null = & docker version 2>$null
    return ($LASTEXITCODE -eq 0)
}

# 当前进程是不是管理员。
function Test-IsElevated {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# CPU 是不是 ARM64（只看环境变量，不依赖 .NET 的 RuntimeInformation）。
function Test-IsArm64 {
    $arch = ""
    if ($env:PROCESSOR_ARCHITEW6432) { $arch = $env:PROCESSOR_ARCHITEW6432 }
    elseif ($env:PROCESSOR_ARCHITECTURE) { $arch = $env:PROCESSOR_ARCHITECTURE }
    return ($arch -eq "ARM64")
}

# 当前这个 PowerShell 进程是不是 64 位。32 位程序里起来的装不了 Docker Desktop。
function Test-Is64BitProcess {
    return [Environment]::Is64BitProcess
}

# 当前系统是不是 Windows 10（Windows 11 从内部版本 22000 起）。只读注册表；读不到、转不成数字都算「不是」，不动用户配置。
function Test-IsWindows10 {
    try {
        $cv = Get-ItemProperty -Path "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion" -ErrorAction Stop
        [int]$build = 0
        if (-not [int]::TryParse([string]$cv.CurrentBuildNumber, [ref]$build)) { return $false }
        return (([int]$cv.CurrentMajorVersionNumber -eq 10) -and ($build -lt 22000))
    } catch {
        return $false
    }
}

# 给一段 .wslconfig 的文本，算出「把 guiApplications 设成 false」之后的新文本。
# 回一个对象：Changed＝要不要写回；State＝already（已经是 false）／has-key（已有别的取值，不动）／inserted（加进已有的 [wsl2] 段）／appended（新加 [wsl2] 段）；Text＝新文本（不用改时为 $null）。
function Get-WslConfigWithGuiOff([string]$Text) {
    $nl = "`r`n"
    if ($Text.Contains("`n") -and (-not $Text.Contains("`r`n"))) { $nl = "`n" }
    $lines = @($Text -split "`r?`n")
    $sectionIndex = -1
    $keyIndex = -1
    $lastLineIndex = -1
    $inWsl2 = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $t = $lines[$i].Trim()
        if ($t -match '^\[(.+)\]$') {
            $inWsl2 = ($Matches[1].Trim() -ieq "wsl2")
            if ($inWsl2 -and ($sectionIndex -lt 0)) { $sectionIndex = $i }
            continue
        }
        if (-not $inWsl2) { continue }
        if (($t -eq "") -or $t.StartsWith(";") -or $t.StartsWith("#")) { continue }
        $eq = $t.IndexOf("=")
        if (($keyIndex -lt 0) -and ($eq -gt 0) -and ($t.Substring(0, $eq).Trim() -ieq "guiApplications")) { $keyIndex = $i }
        $lastLineIndex = $i
    }
    $result = [pscustomobject]@{ Changed = $false; State = ""; Text = $null }
    if ($keyIndex -ge 0) {
        $kv = $lines[$keyIndex]
        $val = $kv.Substring($kv.IndexOf("=") + 1).Trim().ToLower()
        if ($val -eq "false") { $result.State = "already" } else { $result.State = "has-key" }
        return $result
    }
    if ($sectionIndex -ge 0) {
        $at = $sectionIndex + 1
        if ($lastLineIndex -ge 0) { $at = $lastLineIndex + 1 }
        $new = @()
        $new += $lines[0..($at - 1)]
        $new += "guiApplications=false"
        if ($at -lt $lines.Count) { $new += $lines[$at..($lines.Count - 1)] }
        $result.Changed = $true
        $result.State = "inserted"
        $result.Text = ($new -join $nl)
        return $result
    }
    $result.Changed = $true
    $result.State = "appended"
    if ($Text.Trim() -eq "") {
        $result.Text = "[wsl2]" + $nl + "guiApplications=false"
    } else {
        $result.Text = ($Text.TrimEnd([char[]]"`r`n") + $nl + $nl + "[wsl2]" + $nl + "guiApplications=false")
    }
    return $result
}

# Windows 10 上替当前用户关掉 WSL 的图形程序（README 三十六.7：WSLg 在 Windows 10 上弹 rdclientax.dll 报错，本产品用不到）。
# 只动当前用户自己的 %UserProfile%\.wslconfig，不需要管理员；Windows 11 不动；出任何问题只提示、不中断安装。
# 回 already／has-key／inserted／appended／skip／error。
function Set-WslGuiOff {
    $path = $null
    if ($env:USERPROFILE) { $path = Join-Path $env:USERPROFILE ".wslconfig" }
    if (-not $path) { return "skip" }
    if (-not (Test-IsWindows10)) { return "skip" }
    $utf8 = New-Object System.Text.UTF8Encoding -ArgumentList $false
    $utf8Strict = New-Object System.Text.UTF8Encoding -ArgumentList @($false, $true)
    try {
        $text = ""
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            $bytes = [System.IO.File]::ReadAllBytes($path)
            if (($bytes.Length -ge 2) -and ($bytes[0] -eq 0xFF) -and ($bytes[1] -eq 0xFE)) {
                # 旧版记事本、PowerShell 重定向存出来的 UTF-16：WSL 读不了这种编码，改写时顺手换成 UTF-8
                $text = [System.Text.Encoding]::Unicode.GetString($bytes, 2, $bytes.Length - 2)
            } elseif (($bytes.Length -ge 3) -and ($bytes[0] -eq 0xEF) -and ($bytes[1] -eq 0xBB) -and ($bytes[2] -eq 0xBF)) {
                $text = $utf8Strict.GetString($bytes, 3, $bytes.Length - 3)
            } else {
                $text = $utf8Strict.GetString($bytes)
            }
        }
        $r = Get-WslConfigWithGuiOff $text
        if (-not $r.Changed) {
            if ($r.State -eq "has-key") {
                Write-Host ("提示：" + $path + " 里已有 guiApplications 设置，没有动它。如果开机还弹「请确保 rdclientax.dll 在路径中」，请把那一行改成 guiApplications=false。")
            }
            return $r.State
        }
        [System.IO.File]::WriteAllText($path, $r.Text, $utf8)
        Write-Host ("Windows 10：已在 " + $path + " 写入 guiApplications=false（关掉 WSL 的图形程序——它在 Windows 10 上会弹「请确保 rdclientax.dll 在路径中」，本产品用不到）。")
        Write-Host "       要重启电脑一次才生效（WSL 现在没在跑的话，下次启动就生效）。"
        return $r.State
    } catch {
        Write-Host ("提示：没能自动关掉 WSL 的图形程序（" + $_.Exception.Message + "）。Windows 10 上它可能弹「请确保 rdclientax.dll 在路径中」。")
        Write-Host "       手动办法：在文件资源管理器地址栏输入 %UserProfile%\.wslconfig 回车，确认文件里有下面两行（已有 [wsl2] 段就只加第二行），存成 UTF-8 编码，再重启电脑："
        Write-Host "       [wsl2]"
        Write-Host "       guiApplications=false"
        return "error"
    }
}

# 从注册表的「已安装程序」登记里找 WSL 的版本号；找不到、读不了、转不成版本号都返回 $null（整段包在 try/catch 里）。
# 注册表里的登记名是队长按常见写法定的、未在真机验证，找不到就回落到命令输出。
function Get-WslVersionFromRegistry {
    try {
        foreach ($p in @(
            "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
            "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*",
            "HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*"
        )) {
            $items = Get-ItemProperty -Path $p -ErrorAction SilentlyContinue
            foreach ($item in $items) {
                if ($item.DisplayName -and ($item.DisplayName -like "*Windows Subsystem for Linux*") -and $item.DisplayVersion) {
                    return [version]$item.DisplayVersion
                }
            }
        }
    } catch {
        return $null
    }
    return $null
}

# 版本号先取注册表登记那一路，取不到再走 wsl.exe --version 第一行抓版本号；命令不存在、退出码非 0、抓不到都返回 $null。
# wsl.exe 往标准输出写的是 UTF-16 双字节编码，每个字符后面跟一个 NUL；
# Windows PowerShell 5.1 按代码页解码后那些 NUL 字符还在，正则直接对不上，
# 结果每次都判成「没装 WSL」，重启后再跑还会装一遍、遇到 msiexec 报「已安装」就卡死。
# 所以先去 NUL 再匹配。（队长判断，未在真机验证；出处 microsoft/WSL issue 4607。）
function Get-WslVersion {
    $fromRegistry = Get-WslVersionFromRegistry
    if ($fromRegistry) { return $fromRegistry }
    $lines = $null
    try {
        $lines = & wsl.exe --version
    } catch {
        return $null
    }
    if ($LASTEXITCODE -ne 0) { return $null }
    if (-not $lines) { return $null }
    $first = @($lines)[0]
    if (-not $first) { return $null }
    $clean = $first -replace "`0", ""
    if ($clean -match '\d+(\.\d+){2,3}') {
        return [version]$Matches[0]
    }
    return $null
}

function Test-VersionAtLeast($v, $min) {
    if (-not $v) { return $false }
    try {
        return ([version]$v -ge [version]$min)
    } catch {
        return $false
    }
}

# Windows 的「虚拟机平台」可选组件是不是已经启用。
function Test-VmpEnabled {
    try {
        $feature = Get-CimInstance Win32_OptionalFeature -Filter "Name='VirtualMachinePlatform'"
        if (-not $feature) { return $false }
        return ($feature.InstallState -eq 1)
    } catch {
        return $false
    }
}

# Docker Desktop 的安装现场探测：把「装没装、登记好不好」判成四种现场之一，依据一并带回。
# 四种现场：installed＝登记指向的目录里 resources\com.docker.backend.exe 在；
#           broken-reg＝登记缺或指错，但整机目录里程序文件齐（Docker Desktop.exe 与后端都在）；
#           not-installed＝程序文件不全；per-user＝按用户安装（%LOCALAPPDATA%\Programs\DockerDesktop）。
# 判法依据（2026-12-09 排障判读，出处＝包内启动器 Docker Desktop.exe 的读法）：启动器先读两处登记——
#   HKLM/HKCU 的 SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Docker Desktop 的 InstallLocation，
#   开不了再退回 HKLM 的 SOFTWARE\Docker Inc.\Docker Desktop 的 AppPath（值＝安装目录，不是程序文件）——
#   然后看「该目录\resources\com.docker.backend.exe」在不在；都不在就报 getting backend binary path。
function Get-DockerDesktopState {
    $backendRel = "resources\com.docker.backend.exe"
    $result = [pscustomobject]@{
        State = "not-installed"
        InstallDir = ""
        RegSource = ""
        RegValue = ""
        BackendPresent = $false
        Detail = ""
    }
    $regNotes = @()
    $regDefs = @(
        @{ Source = "HKLM 卸载登记 InstallLocation"; Key = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Docker Desktop"; Value = "InstallLocation" },
        @{ Source = "HKCU 卸载登记 InstallLocation"; Key = "HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Docker Desktop"; Value = "InstallLocation" },
        @{ Source = "HKLM AppPath"; Key = "HKLM:\SOFTWARE\Docker Inc.\Docker Desktop"; Value = "AppPath" },
        @{ Source = "HKCU AppPath"; Key = "HKCU:\SOFTWARE\Docker Inc.\Docker Desktop"; Value = "AppPath" }
    )
    foreach ($d in $regDefs) {
        $dir = ""
        try {
            $item = Get-ItemProperty -Path $d.Key -ErrorAction Stop
            $dir = [string]$item.($d.Value)
        } catch {
            $dir = ""
        }
        if (-not $dir) {
            $regNotes += ($d.Source + "：没读到")
            continue
        }
        $dir = $dir.Trim()
        $backend = Join-Path $dir $backendRel
        if (Test-Path -LiteralPath $backend) {
            $result.State = "installed"
            $result.InstallDir = $dir
            $result.RegSource = $d.Source
            $result.RegValue = $dir
            $result.BackendPresent = $true
            $result.Detail = ("登记 " + $d.Source + " 指向 " + $dir + "，那里 " + $backendRel + " 在。")
            return $result
        }
        $regNotes += ($d.Source + "：读到 " + $dir + "，但那里没有 " + $backendRel)
    }
    # 按用户安装（判据：那个目录里 Docker Desktop.exe 在；后端在不在记进 BackendPresent）。
    if ($env:LOCALAPPDATA) {
        $localDir = Join-Path $env:LOCALAPPDATA "Programs\DockerDesktop"
        if (Test-Path -LiteralPath (Join-Path $localDir "Docker Desktop.exe")) {
            $localBackendOk = (Test-Path -LiteralPath (Join-Path $localDir $backendRel))
            if ($localBackendOk) { $tail = "在。" } else { $tail = "不在。" }
            $result.State = "per-user"
            $result.InstallDir = $localDir
            $result.BackendPresent = $localBackendOk
            $result.Detail = ("按用户安装（" + $localDir + "），那里 " + $backendRel + $tail)
            return $result
        }
    }
    # 整机目录里程序文件齐＝登记坏了（缺或指错）；不全＝没装好。
    $machineExeOk = $false
    $machineBackendOk = $false
    $machineDir = ""
    if ($env:ProgramFiles) {
        $machineDir = Join-Path $env:ProgramFiles "Docker\Docker"
        $machineExeOk = (Test-Path -LiteralPath (Join-Path $machineDir "Docker Desktop.exe"))
        $machineBackendOk = (Test-Path -LiteralPath (Join-Path $machineDir $backendRel))
    }
    if ($machineExeOk -and $machineBackendOk) {
        $result.State = "broken-reg"
        $result.InstallDir = $machineDir
        $result.BackendPresent = $true
        $result.Detail = ("登记没读到有效值（" + ($regNotes -join "；") + "），但 " + $machineDir + " 里程序文件齐。")
        return $result
    }
    $result.Detail = ("登记没读到有效值（" + ($regNotes -join "；") + "）；整机目录里 Docker Desktop.exe 在=" + $machineExeOk + "、" + $backendRel + " 在=" + $machineBackendOk + "；按用户目录（%LOCALAPPDATA%\Programs\DockerDesktop）没找到程序。")
    return $result
}

# 现场 broken-reg 的修法（只在管理员窗口里调）：把 HKLM 的 SOFTWARE\Docker Inc.\Docker Desktop
# 的 AppPath 补成安装目录（这个值该填目录——2026-12-09 排障流水第 3 条那次把它写成了程序文件路径，
# 启动器拿它拼后端路径就找不着了），写完用 reg query 核一遍。成功回 $true，窗口里写明做了什么。
function Repair-DockerDesktopRegistration([string]$Dir) {
    $key = "HKLM\SOFTWARE\Docker Inc.\Docker Desktop"
    $null = & reg add $key /v AppPath /t REG_SZ /d $Dir /f
    if ($LASTEXITCODE -ne 0) {
        Write-Host ("       补登记没写进去（reg add 返回码 " + $LASTEXITCODE + "）。")
        return $false
    }
    $out = & reg query $key /v AppPath
    $joined = (@($out) -join "`n")
    if (($LASTEXITCODE -ne 0) -or (-not $joined.Contains($Dir))) {
        Write-Host ("       登记写进去了，但 reg query 核出来不对（查到：" + $joined.Replace("`n", " / ") + "）。")
        return $false
    }
    Write-Host ("       已把安装登记（" + $key + " 的 AppPath）补成安装目录 " + $Dir + "：Docker Desktop 启动时找不到组件的毛病应该好了。")
    return $true
}

# 从 SHA256SUMS 里取某个相对路径的 sha256；没有记录返回 $null。
function Get-ExpectedSha256($sumsFile, $relPath) {
    if (-not (Test-Path -LiteralPath $sumsFile)) { return $null }
    foreach ($line in (Get-Content -LiteralPath $sumsFile)) {
        if ($line -match "^([0-9a-fA-F]{64})[ \t]+\*?(.+)$") {
            if ($Matches[2].Trim() -eq $relPath) {
                return $Matches[1].ToLower()
            }
        }
    }
    return $null
}

# 两个前置件安装包都在、都在 SHA256SUMS 里有记录、现算 sha256 一致。不符就抛错。
function Assert-PrereqFiles {
    $msiPath = Join-Path $PrereqDir $WslMsiName
    $dockerPath = Join-Path $PrereqDir $DockerInstallerName
    foreach ($p in @($msiPath, $dockerPath)) {
        if (-not (Test-Path -LiteralPath $p)) {
            throw ("前置件安装包缺失：" + $p + "。请确认整个文件夹（连 prereq 子文件夹）完整拷贝后再装。")
        }
    }
    foreach ($rel in @(($PrereqRelDir + "/" + $WslMsiName), ($PrereqRelDir + "/" + $DockerInstallerName))) {
        $expected = Get-ExpectedSha256 $SumsFile $rel
        if (-not $expected) {
            throw ("SHA256SUMS 里没有 " + $rel + " 的记录：请重新拷贝整个文件夹。")
        }
        $abs = Join-Path $PrereqDir (Split-Path -Leaf $rel)
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $abs).Hash.ToLower()
        if ($actual -ne $expected) {
            throw ("前置件安装包校验不符：" + $rel + "（现算 " + $actual + "，SHA256SUMS 记 " + $expected + "）。请重新拷贝整个文件夹。")
        }
    }
}

# 起一个安装程序并等它结束，返回它的退出码。第二个参数是已经拼好的参数字符串，原样交给安装程序；
# 含空格的值（路径）由调用方自己加引号，开关不加。
function Invoke-InstallerProcess($exePath, $argLine) {
    $proc = Start-Process -FilePath $exePath -ArgumentList $argLine -Wait -PassThru
    return $proc.ExitCode
}

# 启用 Windows 的「虚拟机平台」可选组件，返回 dism 的退出码。
function Enable-VirtualMachinePlatform {
    # Out-Host：dism 自己的输出留在窗口里，但不进 PowerShell 的输出流（否则会污染返回值）。
    & dism.exe /online /enable-feature /featurename:VirtualMachinePlatform /all /norestart | Out-Host
    return $LASTEXITCODE
}

# 把系统与用户两级 PATH 重新读进本进程，再补上 Docker 的命令行目录。
function Update-DockerPath {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @()
    if ($machine) { $parts += $machine }
    if ($user) { $parts += $user }
    if ($env:ProgramFiles) {
        $dockerBin = Join-Path $env:ProgramFiles "Docker\Docker\resources\bin"
        if (Test-Path -LiteralPath $dockerBin) { $parts += $dockerBin }
    }
    if ($parts.Count -gt 0) { $env:Path = ($parts -join ";") }
}

# 装 WSL、虚拟机平台与 Docker Desktop（只在提权窗口里跑）：一轮装完，最后统一提示重启。返回 0＝就绪、2＝要重启；失败一律抛错。
function Invoke-PrereqInstall {
    if (-not (Test-IsElevated)) {
        throw "本命令只在安装程序自动拉起的管理员窗口里运行，请双击 install.bat"
    }

    Write-Host "[1/5] 校验安装包…"
    Assert-PrereqFiles
    Write-Host "       两个安装包都在，sha256 对得上。"

    $procArch = ""
    if ($env:PROCESSOR_ARCHITEW6432) { $procArch = $env:PROCESSOR_ARCHITEW6432 }
    if (-not $procArch) { $procArch = $env:PROCESSOR_ARCHITECTURE }
    $isIntel64 = (($procArch -eq "AMD64") -or ($procArch -eq "x64"))
    if ((-not $isIntel64) -or (Test-IsArm64)) {
        throw "本安装包只适用于 Intel／AMD 芯片的 64 位 Windows"
    }
    if (-not (Test-Is64BitProcess)) {
        throw "安装是从 32 位程序里启动的：请在「文件资源管理器」里找到安装文件夹，直接双击 install.bat"
    }

    Write-Host "即将安装 Docker Desktop 和 WSL。Docker 的订阅服务条款由安装程序代为接受（https://www.docker.com/legal/docker-subscription-service-agreement/），不想接受请现在关闭窗口。"

    $needRestart = $false

    Write-Host "[2/5] 检查 WSL…"
    $wsl = Get-WslVersion
    if (Test-VersionAtLeast $wsl $MinWslVersion) {
        Write-Host ("       已装 WSL（" + $wsl + "，不低于 " + $MinWslVersion + "），跳过。")
    } else {
        $msiPath = Join-Path $PrereqDir $WslMsiName
        $msiexec = Join-Path $env:SystemRoot "System32\msiexec.exe"
        $wslLog = Join-Path $env:TEMP "__SLUG__-wsl-install.log"
        Write-Host ("       正在安装 WSL（" + $WslMsiName + "），几分钟，请不要关窗口…")
        $rc = Invoke-InstallerProcess $msiexec ('/i "' + $msiPath + '" /qn /norestart /l*v "' + $wslLog + '"')
        if (($rc -ne 0) -and ($rc -ne 3010)) {
            throw ("安装 WSL 失败（msiexec 返回码 " + $rc + "）。安装日志：" + $wslLog)
        }
        if ($rc -eq 3010) {
            $needRestart = $true
            Write-Host "       WSL 已装好，但需要重启电脑。"
        } else {
            Write-Host "       WSL 已装好。"
        }
    }

    Write-Host "[3/5] 检查虚拟机平台…"
    if (Test-VmpEnabled) {
        Write-Host "       虚拟机平台已启用，跳过。"
    } else {
        Write-Host "       正在启用「虚拟机平台」（Windows 可选组件），几分钟，请不要关窗口…"
        $rc = Enable-VirtualMachinePlatform
        if (($rc -ne 0) -and ($rc -ne 3010)) {
            throw ("启用虚拟机平台失败（dism 返回码 " + $rc + "）。")
        }
        $needRestart = $true
        Write-Host "       虚拟机平台已启用，需要重启电脑才能生效。"
    }

    Write-Host "[4/5] 检查 Docker Desktop…"
    $dd = Get-DockerDesktopState
    if ($dd.State -eq "installed") {
        Write-Host "       Docker Desktop 已安装，跳过。"
    } elseif ($dd.State -eq "broken-reg") {
        Write-Host "       Docker Desktop 的程序文件都在，但安装登记坏了（启动会报 getting backend binary path），正在补登记…"
        if (-not (Repair-DockerDesktopRegistration $dd.InstallDir)) {
            throw ("补登记没成功（" + $dd.Detail + "）。请把本窗口原文发给维护者；Docker Desktop 自己的日志在 %LOCALAPPDATA%\Docker\log\host\Docker Desktop.exe.log。")
        }
    } elseif ($dd.State -eq "per-user") {
        if ($dd.BackendPresent) {
            Write-Host ("       检测到按用户安装的 Docker Desktop（" + $dd.InstallDir + "），能用，跳过整机安装。")
        } else {
            throw "这台电脑上是按用户安装的 Docker Desktop，程序文件不齐、用不了：请先在「设置 → 应用」里卸载它，再双击 install.bat 整机重装。"
        }
    } else {
        $dockerExe = Join-Path $PrereqDir $DockerInstallerName
        Write-Host "       正在安装 Docker Desktop（几分钟），请不要关窗口…"
        $rc = Invoke-InstallerProcess $dockerExe 'install --accept-license --backend=wsl-2'
        if ($rc -eq 0) {
            Write-Host "       Docker Desktop 已装好。"
        } elseif ($rc -eq 3010) {
            $needRestart = $true
            Write-Host "       Docker Desktop 已装好，需要重启电脑。"
        } elseif ($needRestart) {
            # 前面装的 WSL 和虚拟机平台还没重启生效，Docker 这次没装上：重启后再来，不算失败。
            Write-Host ("       Docker Desktop 这次没有装上（安装程序返回码 " + $rc + "）。")
            Write-Host "需要重启电脑一次：请重启后再双击 install.bat，会自动接着装。"
            return 2
        } else {
            throw ("Docker Desktop 安装失败（安装程序返回码 " + $rc + "）。")
        }
        # 装完再核一次登记：登记没落好，Docker Desktop 启动就会报 getting backend binary path 起不来（2026-12-09 排障）。
        $ddAfter = Get-DockerDesktopState
        if ($ddAfter.State -ne "installed") {
            throw ("Docker Desktop 装完了（安装程序返回码 " + $rc + "），但安装登记没有落好（" + $ddAfter.Detail + "）。请把本窗口原文发给维护者；Docker Desktop 自己的日志在 %LOCALAPPDATA%\Docker\log\host\Docker Desktop.exe.log。")
        }
    }

    Write-Host "[5/5] 检查是否需要重启…"
    if ($needRestart) {
        Write-Host "需要重启电脑一次：请重启后再双击 install.bat，会自动接着装。"
        return 2
    }
    Write-Host "       不需要重启。"
    Write-Host "前置组件安装完成。"
    return 0
}

# 在原来的窗口里提权另开一个管理员窗口跑 prereq 子命令，返回那个窗口的退出码。
# Opening＝提权前印的开场白：不传（没装好的首装现场）用原来的那句；传了（如补登记现场）按现场说。
function Invoke-ElevatedPrereq {
    param([string]$Opening)
    if ($Opening) {
        Write-Host $Opening
    } else {
        Write-Host "这台电脑还没有安装 Docker。安装包里自带了所需的 Docker Desktop 和 WSL，接下来自动安装。会弹出「用户账户控制」窗口，请点「是」；整个过程一般只需要重启电脑一次；安装在新开的窗口里进行，请看那个窗口。"
    }
    try {
        $proc = Start-Process powershell.exe -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", 'prereq') -Verb RunAs -Wait -PassThru
        return $proc.ExitCode
    } catch {
        throw "你取消了管理员授权，没有安装任何东西。想继续请重新双击 install.bat，在弹出的窗口点「是」。"
    }
}

# 保证 Docker 引擎能用：没有 Docker Desktop 就先自动装前置件。
function Invoke-EnsureDocker {
    # Windows 10：先替当前用户关掉 WSL 的图形程序（它会弹 rdclientax.dll 报错，本产品用不到；ZT 2026-12-07 人令「要修」）。
    $null = Set-WslGuiOff
    if (Test-DockerEngine) { return }
    $dd = Get-DockerDesktopState
    if ($dd.State -eq "per-user") {
        if (-not $dd.BackendPresent) {
            Fail "这台电脑上是按用户安装的 Docker Desktop，但程序文件不齐、用不了：请先在「设置 → 应用」里卸载它，再双击 install.bat 整机重装。"
        }
        # 能用：照旧跳过安装，直接往下起引擎。
    } elseif ($dd.State -eq "broken-reg") {
        if ($Command -ne "install") {
            # start.bat 这条路（非管理员）要写 HKLM 的登记：不悄悄跳过、不假装修好，指路 install.bat。
            Fail "Docker Desktop 的程序文件都在，但安装登记坏了（Docker Desktop 启动会报 getting backend binary path）：请以管理员身份运行一次 install.bat，它会自动把登记补好。"
        }
        # install.bat 这条路：走一遍前置件流程，管理员窗口的 [4/5] 会把登记补好。
    }
    if (($dd.State -eq "not-installed") -or ($dd.State -eq "broken-reg")) {
        $rc = 0
        try {
            if ($dd.State -eq "broken-reg") {
                $rc = Invoke-ElevatedPrereq -Opening "Docker Desktop 的安装登记坏了，需要管理员权限修一下。接下来会弹出「用户账户控制」窗口，请点「是」；修补在新开的窗口里进行，请看那个窗口。"
            } else {
                $rc = Invoke-ElevatedPrereq
            }
        } catch {
            Fail $_.Exception.Message
        }
        if ($rc -eq 2) {
            Fail "装到这里需要重启电脑一次：请重启后再双击 install.bat，会自动接着装。"
        }
        if ($rc -ne 0) {
            Fail "前置组件没有装成功：请看刚才那个管理员窗口里的提示。"
        }
        Update-DockerPath
        if ($dd.State -eq "not-installed") {
            Write-Host "Docker 第一次启动会弹出它自己的欢迎窗口：点「跳过」即可，不用登录、不用注册；跳过后回到本窗口等它自动继续。"
        } else {
            Write-Host "已补好 Docker Desktop 的安装登记：Docker Desktop 启动时找不到组件的毛病应该好了。"
        }
    }
    Assert-DockerEngine
}

function Start-DockerDesktop {
    # 按现场决定从哪个程序起：登记指向的目录（装好了）／按用户目录（per-user）／整机默认目录（其余）。
    $dd = Get-DockerDesktopState
    $exe = ""
    if ($dd.State -eq "installed") {
        $exe = Join-Path $dd.InstallDir "Docker Desktop.exe"
    } elseif (($dd.State -eq "per-user") -and $env:LOCALAPPDATA) {
        $exe = Join-Path (Join-Path $env:LOCALAPPDATA "Programs\DockerDesktop") "Docker Desktop.exe"
    } elseif ($env:ProgramFiles) {
        $exe = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
    }
    if ((-not $exe) -or (-not (Test-Path -LiteralPath $exe))) { return $false }
    Write-Host "       Docker Desktop 没在运行，正在帮你启动（第一次启动要久一些，最长等 10 分钟）…"
    Start-Process -FilePath $exe
    for ($i = 0; $i -lt 120; $i++) {
        Start-Sleep -Seconds 5
        if (Test-DockerEngine) { return $true }
    }
    return $false
}

function Assert-DockerEngine {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Update-DockerPath
    }
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Fail "这台电脑还没有安装 Docker：请先双击 install.bat（会自动安装所需的 Docker Desktop 和 WSL）。"
    }
    if (-not (Test-DockerEngine)) {
        if (-not (Start-DockerDesktop)) {
            Fail "Docker Desktop 没能在 10 分钟内运行起来。如果它停在欢迎窗口，先在里面点「跳过」。如果是刚装好前置组件，请先重启电脑，再双击 install.bat；还不行，请打开 Docker Desktop 看它有没有报错，并确认电脑已在 BIOS 里开启虚拟化。"
        }
    }
}

function Get-ContainerExists {
    $filter = 'name=^/' + $ContainerName + '$'
    $ids = & docker ps -a --filter $filter --format "{{.ID}}"
    return ($LASTEXITCODE -eq 0 -and $ids)
}

function Ensure-Container {
    if (Get-ContainerExists) {
        $img = & docker inspect -f "{{.Config.Image}}" $ContainerName
        if ($LASTEXITCODE -ne 0) { Fail "检查容器用的镜像失败。" }
        if ($img -ne $ImageName) {
            Write-Host "       容器还是旧版本的：先删掉再用当前版本重建（数据在数据卷里，不会丢）。"
            & docker rm -f $ContainerName | Out-Null
            if ($LASTEXITCODE -ne 0) { Fail "删除旧版本容器失败。" }
            & docker image inspect $ImageName | Out-Null
            if ($LASTEXITCODE -ne 0) { Fail "还没安装：请先双击 install.bat。" }
            & docker @RunArgs $ImageName | Out-Null
            if ($LASTEXITCODE -ne 0) { Fail "创建容器失败。" }
        } else {
            $running = & docker inspect -f "{{.State.Running}}" $ContainerName
            if ($LASTEXITCODE -ne 0) { Fail "检查容器状态失败。" }
            if ($running -ne "true") {
                & docker start $ContainerName | Out-Null
                if ($LASTEXITCODE -ne 0) { Fail "启动容器失败。" }
            }
        }
    } else {
        & docker image inspect $ImageName | Out-Null
        if ($LASTEXITCODE -ne 0) { Fail "还没安装：请先双击 install.bat。" }
        & docker @RunArgs $ImageName | Out-Null
        if ($LASTEXITCODE -ne 0) { Fail "创建并启动容器失败。" }
    }
}

function Test-AppReady {
    # 端口「通」不算数：容器一起来 Docker 就把宿主端口转发挂上了，应用可能还没监听。
    # 要等 /api/health 真应答——200 是就绪；401 是开着登录门禁，也算就绪；
    # 连不上、超时、被重置都是没就绪。不走系统代理。
    try {
        $req = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:8410/api/health")
        $req.Proxy = $null
        $req.Timeout = 5000
        $req.ReadWriteTimeout = 5000
        $resp = $req.GetResponse()
        $code = [int]$resp.StatusCode
        $resp.Close()
        return ($code -eq 200)
    } catch [System.Net.WebException] {
        $r = $_.Exception.Response
        if ($r) {
            $code = [int]$r.StatusCode
            $r.Close()
            if ($code -eq 401) { return $true }
        }
        return $false
    } catch {
        return $false
    }
}

function Wait-AppReady {
    Write-Host "       等服务就绪（最长等 3 分钟）…"
    $deadline = (Get-Date).AddSeconds(180)
    while ((Get-Date) -lt $deadline) {
        if (Test-AppReady) { return $true }
        Start-Sleep -Seconds 3
    }
    return $false
}

function Find-EdgeExe {
    $cands = @()
    if (${env:ProgramFiles(x86)}) {
        $cands += Join-Path ${env:ProgramFiles(x86)} "Microsoft\Edge\Application\msedge.exe"
    }
    if ($env:ProgramFiles) {
        $cands += Join-Path $env:ProgramFiles "Microsoft\Edge\Application\msedge.exe"
    }
    foreach ($c in $cands) {
        if (Test-Path -LiteralPath $c) { return $c }
    }
    return $null
}

function Open-Window {
    $edge = Find-EdgeExe
    if ($edge) {
        Start-Process -FilePath $edge -ArgumentList ("--app=" + $AppUrl)
    } else {
        Start-Process $AppUrl
    }
}

function Set-Shortcut {
    $desktop = [Environment]::GetFolderPath("Desktop")
    if (-not $desktop) { Fail "找不到桌面文件夹，放不了快捷方式。" }
    $lnkPath = Join-Path $desktop $ShortcutName
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut($lnkPath)
    $sc.TargetPath = Join-Path $PSScriptRoot "start.bat"
    $sc.WorkingDirectory = $PSScriptRoot
    $sc.Description = "AI 工作台"
    $edge = Find-EdgeExe
    if ($edge) { $sc.IconLocation = ($edge + ",0") }
    $sc.Save()
}

function Invoke-Install {
    Write-Host "[1/8] 检查 Docker 引擎…"
    Invoke-EnsureDocker

    Write-Host "[2/8] 校验镜像包…"
    if (-not (Test-Path -LiteralPath $ImageTar)) {
        Fail ("找不到镜像包 " + $ImageTar + " ：请确认整个文件夹（含 image 子文件夹）完整拷贝后再装。")
    }
    if (-not (Test-Path -LiteralPath $SumsFile)) {
        Fail "找不到 SHA256SUMS 校验文件：请重新拷贝整个文件夹。"
    }
    $tarRel = "image/__PRODUCT_IMAGE__-" + $Version + ".tar.gz"
    $expected = Get-ExpectedSha256 $SumsFile $tarRel
    if (-not $expected) {
        Fail ("SHA256SUMS 里没有 " + $tarRel + " 的记录：请重新拷贝整个文件夹。")
    }
    Write-Host "       校验镜像包完整（几 GB 的文件要算一会儿）…"
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $ImageTar).Hash.ToLower()
    if ($actual -ne $expected) {
        Fail "镜像包损坏，请重新拷贝整个文件夹。"
    }

    Write-Host "[3/8] 导入镜像…"
    $null = & docker image inspect $ImageName 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "       首次安装要几分钟，请不要关窗口…"
        & docker load -i $ImageTar
        if ($LASTEXITCODE -ne 0) { Fail "镜像导入失败：请确认镜像包完整后重新双击 install.bat。" }
    } else {
        Write-Host "       镜像已存在，跳过导入。"
    }

    Write-Host "[4/8] 准备数据卷…"
    foreach ($v in @("__VOLUME_PREFIX__-share", "__VOLUME_PREFIX__-runtime", "__VOLUME_PREFIX__-data", "__VOLUME_PREFIX__-workspace")) {
        & docker volume create $v | Out-Null
        if ($LASTEXITCODE -ne 0) { Fail ("创建数据卷 " + $v + " 失败。") }
    }

    Write-Host "[5/8] 启动容器…"
    Ensure-Container

    Write-Host "[6/8] 等服务就绪…"
    if (-not (Wait-AppReady)) {
        Fail "服务 3 分钟内没有就绪：请确认 Docker Desktop 正常运行，再重新双击本文件。"
    }

    Write-Host "[7/8] 创建桌面图标…"
    Set-Shortcut

    Write-Host "[8/8] 打开工作台窗口…"
    Open-Window

    Write-Host ""
    Write-Host "安装完成！以后双击桌面上的「AI 工作台」图标即可使用；要停后台就双击 stop.bat。"
}

function Invoke-Start {
    Write-Host "[1/4] 检查 Docker 引擎…"
    Invoke-EnsureDocker

    Write-Host "[2/4] 启动容器…"
    Ensure-Container

    Write-Host "[3/4] 等服务就绪…"
    if (-not (Wait-AppReady)) {
        Fail "服务 3 分钟内没有就绪：请确认 Docker Desktop 正常运行，再重新双击本文件。"
    }

    Write-Host "[4/4] 打开工作台窗口…"
    Open-Window
    Write-Host "工作台已打开。"
}

function Invoke-Stop {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Host "这台电脑还没有 Docker，后台本来就没有在跑。"
        return
    }
    if (-not (Test-DockerEngine)) {
        Write-Host "Docker Desktop 没在运行，后台本来就没有在跑。"
        return
    }
    Write-Host "正在停止…"
    & docker stop $ContainerName | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail "停止容器失败。" }
    Write-Host "已停止。数据都保留着，下次双击桌面图标即可继续。"
}

function Invoke-Uninstall {
    $answer = Read-Host "确定要卸载「AI 工作台」吗？（输入 y 确认，直接回车取消）"
    if ($answer -ne "y" -and $answer -ne "Y") {
        Write-Host "已取消，什么都没动。"
        return
    }

    $engineUp = $false
    if ((Get-Command docker -ErrorAction SilentlyContinue) -and (Test-DockerEngine)) {
        $engineUp = $true
    }

    if (-not $engineUp) {
        Write-Host "Docker Desktop 没在运行：容器和数据卷这次删不了，只删桌面图标；以后想彻底删，先打开 Docker Desktop 再运行一次本卸载。"
    } else {
        Write-Host "正在删除容器…"
        if (Get-ContainerExists) {
            & docker rm -f $ContainerName | Out-Null
            if ($LASTEXITCODE -ne 0) { Fail "删除容器失败。" }
        }
    }

    $desktop = [Environment]::GetFolderPath("Desktop")
    if ($desktop) {
        $lnkPath = Join-Path $desktop $ShortcutName
        if (Test-Path -LiteralPath $lnkPath) {
            Remove-Item -LiteralPath $lnkPath -Force
            Write-Host "已删除桌面图标。"
        }
    }

    if ($engineUp) {
        $del = Read-Host "要不要连数据（知识库、密钥库、工作目录）一起删？输入「是」才删，直接回车保留"
        if ($del -eq "是") {
            foreach ($v in @("__VOLUME_PREFIX__-share", "__VOLUME_PREFIX__-runtime", "__VOLUME_PREFIX__-data", "__VOLUME_PREFIX__-workspace")) {
                & docker volume rm $v | Out-Null
                if ($LASTEXITCODE -ne 0) {
                    Write-Host ("       数据卷 " + $v + " 没删掉（可能不存在或还在被占用）。")
                }
            }
            Write-Host "数据已删除。"
        } else {
            Write-Host "数据已保留（知识库、密钥库、工作目录都在数据卷里，没动）。"
        }
        Write-Host ("镜像没有删（" + $ImageName + "）。想彻底释放空间：打开 Docker Desktop，在 Images（镜像）列表里删除 __PRODUCT_IMAGE__。")
    }
    Write-Host "本卸载不删除 Docker Desktop 和 WSL（电脑上别的软件可能也在用）；要卸载它们，请在 Windows「设置 → 应用」里操作。"
    Write-Host "卸载完成。"
}

switch ($Command) {
    "install"   { Invoke-Install }
    "start"     { Invoke-Start }
    "stop"      { Invoke-Stop }
    "uninstall" { Invoke-Uninstall }
    "prereq"    {
        try {
            $rc = Invoke-PrereqInstall
        } catch {
            Write-Host ("[失败] " + $_.Exception.Message)
            Read-Host "按回车关闭本窗口" | Out-Null
            exit 1
        }
        Read-Host "按回车关闭本窗口" | Out-Null
        exit $rc
    }
}
