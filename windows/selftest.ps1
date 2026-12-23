# selftest.ps1 — studio.ps1 前置件安装流程的自测（不进包，只在 Linux 上的 PowerShell 7 跑）。
#
# 做法：从 studio.ps1 的语法树里取出全部函数定义并加载（不执行末尾的 switch），
# 先断言「解析零错误」与「没有 PowerShell 7 独有语法节点」，再用同名函数顶替
# 环境探测与安装动作（wsl.exe、msiexec、dism、Docker 安装器……），把前置件子流程
# 的状态机跑一遍。每次被顶替的调用都记进清单，失败一行 FAIL，脚本退出码非 0。
#
# 用法（一次性容器里）：
#   docker run --rm --network none -e DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1 \
#     -e POWERSHELL_TELEMETRY_OPTOUT=1 --entrypoint /opt/pwsh/pwsh \
#     -v <pwsh>:/opt/pwsh:ro -v <仓库>/windows:/w:ro tao:0.22.1 \
#     -NoProfile -NoLogo -NonInteractive -File /w/selftest.ps1

$ErrorActionPreference = "Continue"

$script:Failures = 0
$script:CaseErrors = @()
$script:Calls = @()      # 所有被顶替的调用（按发生顺序）
$script:Actions = @()    # 安装动作：msiexec / dism / docker-installer
$script:InstallerArgLine = ""

function Ok([string]$Message) { Write-Host ("ok: " + $Message) }
function Bad([string]$Message) {
    Write-Host ("FAIL: " + $Message)
    $script:Failures = $script:Failures + 1
}
function Check([bool]$Condition, [string]$Message) {
    if (-not $Condition) { $script:CaseErrors += $Message }
}
function Run-Case([string]$Name, [scriptblock]$Body) {
    $script:CaseErrors = @()
    try {
        & $Body
    } catch {
        $script:CaseErrors += ("意外异常：" + $_.Exception.Message)
    }
    if ($script:CaseErrors.Count -eq 0) {
        Write-Host ("ok: " + $Name)
    } else {
        $script:Failures = $script:Failures + 1
        Write-Host ("FAIL: " + $Name + " —— " + ($script:CaseErrors -join "；"))
    }
    Write-Host ("      顶替调用：" + ($script:Calls -join " → "))
}

# ── 一、解析 studio.ps1，取出全部函数定义 ──────────────────────────────
$studioPath = Join-Path $PSScriptRoot "studio.ps1"
if (-not (Test-Path -LiteralPath $studioPath)) {
    Write-Host ("FAIL: 找不到 studio.ps1（" + $studioPath + "）")
    exit 1
}

$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($studioPath, [ref]$null, [ref]$parseErrors)
if ($parseErrors.Count -gt 0) {
    foreach ($e in $parseErrors) {
        Write-Host ("FAIL: studio.ps1 解析出错：第 " + $e.Extent.StartLineNumber + " 行 " + $e.Message)
    }
    $script:Failures = $script:Failures + 1
} else {
    Ok "studio.ps1 解析零错误"
}

$forbidden = $ast.FindAll({
    param($node)
    @("TernaryExpressionAst", "NullConditionalExpressionAst", "PipelineChainAst") -contains $node.GetType().Name
}, $true)
if ($forbidden.Count -eq 0) {
    Ok "studio.ps1 里没有 PowerShell 7 独有语法节点（三元／??／?.／&&／|| 链）"
} else {
    foreach ($n in $forbidden) {
        Write-Host ("FAIL: studio.ps1 第 " + $n.Extent.StartLineNumber + " 行有 " + $n.GetType().Name + "（Windows PowerShell 5.1 解析不了）")
    }
    $script:Failures = $script:Failures + 1
}

$funcDefs = $ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst]
}, $true)
foreach ($f in $funcDefs) {
    . ([scriptblock]::Create($f.Extent.Text))
}
Ok ("从 studio.ps1 取到并加载了 " + $funcDefs.Count + " 个函数定义")

# ── 二、读 studio.ps1 里的常量（自测用的文件与假名都对齐真源）────────────
$source = Get-Content -LiteralPath $studioPath -Raw
function Grab-Const([string]$Name) {
    $m = [regex]::Match($source, ('\$' + $Name + '\s*=\s*"([^"]+)"'))
    if (-not $m.Success) { throw ("studio.ps1 里找不到常量 $" + $Name) }
    return $m.Groups[1].Value
}
$WslMsiName = Grab-Const "WslMsiName"
$DockerInstallerName = Grab-Const "DockerInstallerName"
$MinWslVersion = Grab-Const "MinWslVersion"
$PrereqRelDir = Grab-Const "PrereqRelDir"

# 真 Get-WslVersion 与 Test-VersionAtLeast 留着自测（它们会被顶替掉）。
$realGetWslVersion = ${function:Get-WslVersion}
$realTestVersionAtLeast = ${function:Test-VersionAtLeast}
$realSetWslGuiOff = ${function:Set-WslGuiOff}
$realGetWslConfigWithGuiOff = ${function:Get-WslConfigWithGuiOff}
$realTestIsWindows10 = ${function:Test-IsWindows10}
$realGetDockerDesktopState = ${function:Get-DockerDesktopState}
$realRepairDockerDesktopRegistration = ${function:Repair-DockerDesktopRegistration}
$realInvokeElevatedPrereq = ${function:Invoke-ElevatedPrereq}

# ── 三、假的前置件环境 ────────────────────────────────────────────────
$script:TempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("studio-selftest-" + [System.Guid]::NewGuid().ToString("N"))
$PrereqDir = Join-Path $script:TempDir "prereq"
$SumsFile = Join-Path $script:TempDir "SHA256SUMS"
New-Item -ItemType Directory -Path $PrereqDir -Force | Out-Null

function Get-Sha256Hex([string]$Path) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $fs = [System.IO.File]::OpenRead($Path)
    try {
        $bytes = $sha.ComputeHash($fs)
    } finally {
        $fs.Close()
        $sha.Dispose()
    }
    return ([System.BitConverter]::ToString($bytes) -replace "-", "").ToLower()
}

# 两个假安装包：内容一样（sha256 一样，顶替的 Get-FileHash 返回同一个值）。
$payload = "fake prereq installer payload for selftest`n"
Set-Content -LiteralPath (Join-Path $PrereqDir $WslMsiName) -Value $payload -NoNewline -Encoding ascii
Set-Content -LiteralPath (Join-Path $PrereqDir $DockerInstallerName) -Value $payload -NoNewline -Encoding ascii
$script:GoodHash = Get-Sha256Hex (Join-Path $PrereqDir $WslMsiName)
$sumsLines = @(
    ($script:GoodHash + "  " + $PrereqRelDir + "/" + $WslMsiName),
    ($script:GoodHash + "  " + $PrereqRelDir + "/" + $DockerInstallerName)
)
Set-Content -LiteralPath $SumsFile -Value $sumsLines -Encoding ascii

# 这台「机器」的样子：Intel 64 位、有 SystemRoot、PATH 里没有 docker。
# SystemRoot／ProgramFiles／TEMP 给 Linux 下的假路径：真机上它们是 C:\Windows、C:\Program Files、%TEMP%，
# 这里只要 Join-Path 拼得出来就行（拼出来的 msiexec 路径不被真跑，顶替函数只认名字）。
$env:PROCESSOR_ARCHITECTURE = "AMD64"
$env:PROCESSOR_ARCHITEW6432 = ""
$env:SystemRoot = "/fake/windows"
$env:ProgramFiles = "/fake/Program Files"
$env:TEMP = "/fake/temp"

function Reset-State {
    $script:Calls = @()
    $script:Actions = @()
    $script:InstallerArgLine = ""
    $script:InstallerArgLines = @()
    $script:WslRegistryVersion = $null
    $script:Elevated = $true
    $script:Arm64 = $false
    $script:Is64BitProcess = $true
    $script:WslVersion = $null
    $script:VmpEnabled = $true
    $script:DDState = "not-installed"
    $script:DDStateQueue = @()
    $script:DDInstallDir = "/fake/Program Files/Docker\Docker"
    $script:DDBackendPresent = $true
    $script:FakeReg = @{}
    $script:RegAddOk = $true
    $script:RegExitCode = 0
    $script:RegQueryOutput = @()
    $script:StartedExe = ""
    $script:EngineUp = $false
    $script:MsiexecExitCode = 0
    $script:DismExitCode = 0
    $script:InstallerExitCode = 0
    $script:ElevatedExitCode = 0
    $script:ElevatedOpening = ""
    $script:FakeHash = $script:GoodHash
    $script:WslOutput = @()
    $script:WslExitCode = 0
    $script:IsWin10 = $false
}

# ── 四、顶替：环境探测与安装动作 ──────────────────────────────────────
function Test-IsElevated {
    $script:Calls += "Test-IsElevated"
    return $script:Elevated
}
function Test-IsArm64 {
    $script:Calls += "Test-IsArm64"
    return $script:Arm64
}
function Test-Is64BitProcess {
    $script:Calls += "Test-Is64BitProcess"
    return $script:Is64BitProcess
}
function Get-WslVersion {
    $script:Calls += "Get-WslVersion"
    return $script:WslVersion
}
function Test-VmpEnabled {
    $script:Calls += "Test-VmpEnabled"
    return $script:VmpEnabled
}
function Get-DockerDesktopState {
    $script:Calls += "Get-DockerDesktopState"
    $st = $script:DDState
    if ($script:DDStateQueue.Count -gt 0) {
        $st = $script:DDStateQueue[0]
        $script:DDStateQueue = @($script:DDStateQueue | Select-Object -Skip 1)
    }
    return [pscustomobject]@{
        State = $st
        InstallDir = $script:DDInstallDir
        RegSource = ""
        RegValue = ""
        BackendPresent = $script:DDBackendPresent
        Detail = ("（自测桩：现场 " + $st + "）")
    }
}
function Get-FileHash {
    $script:Calls += "Get-FileHash"
    return [pscustomobject]@{ Hash = $script:FakeHash }
}
function Invoke-InstallerProcess($exePath, $argLine) {
    $script:Calls += "Invoke-InstallerProcess"
    $script:InstallerArgLine = [string]$argLine
    $script:InstallerArgLines += [string]$argLine
    if ($exePath -like "*msiexec*") {
        $script:Actions += "msiexec"
        return $script:MsiexecExitCode
    }
    $script:Actions += "docker-installer"
    return $script:InstallerExitCode
}
function Get-WslVersionFromRegistry {
    $script:Calls += "Get-WslVersionFromRegistry"
    return $script:WslRegistryVersion
}
function Enable-VirtualMachinePlatform {
    $script:Calls += "Enable-VirtualMachinePlatform"
    $script:Actions += "dism"
    return $script:DismExitCode
}
function wsl.exe {
    $script:Calls += "wsl.exe"
    $global:LASTEXITCODE = $script:WslExitCode
    if ($script:WslOutput) { $script:WslOutput | ForEach-Object { Write-Output $_ } }
}
function Start-Process {
    $script:Calls += "Start-Process"
    $fp = ""
    for ($i = 0; $i -lt $args.Count; $i++) {
        if (($args[$i] -is [string]) -and ($args[$i] -eq "-FilePath") -and (($i + 1) -lt $args.Count)) { $fp = [string]$args[$i + 1]; break }
    }
    $script:StartedExe = $fp
    return [pscustomobject]@{ ExitCode = 0 }
}
function Update-DockerPath {
    $script:Calls += "Update-DockerPath"
}
function Assert-DockerEngine {
    $script:Calls += "Assert-DockerEngine"
}
function Invoke-ElevatedPrereq {
    $script:Calls += "Invoke-ElevatedPrereq"
    $op = ""
    for ($i = 0; $i -lt $args.Count; $i++) {
        if (($args[$i] -is [string]) -and ($args[$i] -eq "-Opening") -and (($i + 1) -lt $args.Count)) { $op = [string]$args[$i + 1]; break }
    }
    $script:ElevatedOpening = $op
    if ($op) { Write-Host $op }
    return $script:ElevatedExitCode
}
function Test-DockerEngine {
    $script:Calls += "Test-DockerEngine"
    return $script:EngineUp
}
function reg {
    $script:Calls += "reg"
    $argv = @($args)
    if (($argv.Count -gt 0) -and ($argv[0] -eq "add")) {
        if ($script:RegAddOk) { $global:LASTEXITCODE = 0 } else { $global:LASTEXITCODE = 1 }
        return
    }
    if (($argv.Count -gt 0) -and ($argv[0] -eq "query")) {
        $global:LASTEXITCODE = $script:RegExitCode
        if ($script:RegQueryOutput) { return $script:RegQueryOutput }
        return
    }
    $global:LASTEXITCODE = 0
}
function Start-Sleep {
    $script:Calls += "Start-Sleep"
}
function Fail {
    param([string]$Message)
    $script:Calls += "Fail"
    throw $Message
}

function Set-WslGuiOff {
    $script:Calls += "Set-WslGuiOff"
    return "skip"
}
function Test-IsWindows10 {
    $script:Calls += "Test-IsWindows10"
    return $script:IsWin10
}
function Get-ItemProperty {
    $script:Calls += "Get-ItemProperty"
    $path = ""
    for ($i = 0; $i -lt $args.Count; $i++) {
        if (($args[$i] -is [string]) -and ($args[$i] -eq "-Path") -and (($i + 1) -lt $args.Count)) { $path = [string]$args[$i + 1]; break }
    }
    if (($path -ne "") -and ($script:FakeReg.ContainsKey($path))) { return $script:FakeReg[$path] }
    return $script:FakeCv
}

Reset-State

# ── 五、用例 ──────────────────────────────────────────────────────────
Run-Case "① 没提权就抛错，没调任何安装器" {
    Reset-State
    $script:Elevated = $false
    $threw = $false
    $message = ""
    try {
        $rc = Invoke-PrereqInstall 6>$null
    } catch {
        $threw = $true
        $message = $_.Exception.Message
    }
    Check $threw "没有抛错"
    Check ($message -like "*请双击 install.bat*") ("消息里没有「请双击 install.bat」：" + $message)
    Check ($script:Actions.Count -eq 0) ("调了安装器：" + ($script:Actions -join ","))
}

Run-Case "② 安装包 sha256 不符就抛错，没调任何安装器" {
    Reset-State
    $script:FakeHash = ("0" * 64)
    $threw = $false
    $message = ""
    try {
        $rc = Invoke-PrereqInstall 6>$null
    } catch {
        $threw = $true
        $message = $_.Exception.Message
    }
    Check $threw "没有抛错"
    Check ($message -like "*校验不符*") ("消息里没有「校验不符」：" + $message)
    Check ($script:Actions.Count -eq 0) ("调了安装器：" + ($script:Actions -join ","))
}

Run-Case "③ ARM64 芯片就抛错，没调任何安装器" {
    Reset-State
    $script:Arm64 = $true
    $threw = $false
    $message = ""
    try {
        $rc = Invoke-PrereqInstall 6>$null
    } catch {
        $threw = $true
        $message = $_.Exception.Message
    }
    Check $threw "没有抛错"
    Check ($message -like "*64 位 Windows*") ("消息里没有「64 位 Windows」：" + $message)
    Check ($script:Actions.Count -eq 0) ("调了安装器：" + ($script:Actions -join ","))
}

Run-Case "④ 全新机器：msiexec → dism → Docker 安装器，装完返回 2（要重启）" {
    Reset-State
    $script:Elevated = $true
    $script:WslVersion = $null
    $script:VmpEnabled = $false
    $script:DDStateQueue = @("not-installed", "installed")
    $rc = Invoke-PrereqInstall 6>$null
    Check ($rc -eq 2) ("返回码不是 2（实际 " + $rc + "）")
    Check (($script:Actions -join ",") -eq "msiexec,dism,docker-installer") ("调用顺序不对：" + ($script:Actions -join ","))
}

Run-Case "⑤ 重启后再跑：只调一次 Docker 安装器，返回 0" {
    Reset-State
    $script:Elevated = $true
    $script:WslVersion = [version]"3.0.5.0"
    $script:VmpEnabled = $true
    $script:DDStateQueue = @("not-installed", "installed")
    $script:InstallerExitCode = 0
    $rc = Invoke-PrereqInstall 6>$null
    Check ($rc -eq 0) ("返回码不是 0（实际 " + $rc + "）")
    Check (-not ($script:Actions -contains "msiexec")) "调了 msiexec"
    Check (-not ($script:Actions -contains "dism")) "调了 dism"
    Check ((@($script:Actions | Where-Object { $_ -eq "docker-installer" })).Count -eq 1) "Docker 安装器调用次数不是 1"
    Check ($script:InstallerArgLine -eq 'install --accept-license --backend=wsl-2') ("安装器参数行不对：" + $script:InstallerArgLine)
}

Run-Case "⑥ 已有 WSL 2.1.5、平台未启用：跳 msiexec、调 dism、接着调 Docker 安装器、返回 2" {
    Reset-State
    $script:Elevated = $true
    $script:WslVersion = [version]"2.1.5"
    $script:VmpEnabled = $false
    $script:DDStateQueue = @("not-installed", "installed")
    $rc = Invoke-PrereqInstall 6>$null
    Check ($rc -eq 2) ("返回码不是 2（实际 " + $rc + "）")
    Check (-not ($script:Actions -contains "msiexec")) "调了 msiexec"
    Check (($script:Actions -join ",") -eq "dism,docker-installer") ("调用顺序不对：" + ($script:Actions -join ","))
}

Run-Case "⑦ msiexec 返回 1603：抛错，之后不再调 dism 与 Docker 安装器" {
    Reset-State
    $script:Elevated = $true
    $script:WslVersion = $null
    $script:VmpEnabled = $false
    $script:DDStateQueue = @("not-installed", "installed")
    $script:MsiexecExitCode = 1603
    $threw = $false
    $message = ""
    try {
        $rc = Invoke-PrereqInstall 6>$null
    } catch {
        $threw = $true
        $message = $_.Exception.Message
    }
    Check $threw "没有抛错"
    Check ($message -like "*1603*") ("消息里没有返回码 1603：" + $message)
    Check (-not ($script:Actions -contains "dism")) "之后还调了 dism"
    Check (-not ($script:Actions -contains "docker-installer")) "之后还调了 Docker 安装器"
}

Run-Case "⑧ Docker 安装器返回 3010 → 返回 2；返回 1 → 抛错；返回 1 且前面有组件等重启 → 返回 2、不抛错" {
    Reset-State
    $script:Elevated = $true
    $script:WslVersion = [version]"3.0.5.0"
    $script:VmpEnabled = $true
    $script:DDStateQueue = @("not-installed", "installed")
    $script:InstallerExitCode = 3010
    $rc = Invoke-PrereqInstall 6>$null
    Check ($rc -eq 2) ("3010 时返回码不是 2（实际 " + $rc + "）")

    Reset-State
    $script:Elevated = $true
    $script:WslVersion = [version]"3.0.5.0"
    $script:VmpEnabled = $true
    $script:DDStateQueue = @("not-installed", "installed")
    $script:InstallerExitCode = 1
    $threw = $false
    $message = ""
    try {
        $rc = Invoke-PrereqInstall 6>$null
    } catch {
        $threw = $true
        $message = $_.Exception.Message
    }
    Check $threw "返回 1 时没有抛错"
    Check ($message -like "*返回码 1*") ("消息里没有返回码 1：" + $message)

    Reset-State
    $script:Elevated = $true
    $script:WslVersion = $null
    $script:VmpEnabled = $false
    $script:DDStateQueue = @("not-installed", "installed")
    $script:InstallerExitCode = 1
    $threw = $false
    $message = ""
    try {
        $rc = Invoke-PrereqInstall 6>$null
    } catch {
        $threw = $true
        $message = $_.Exception.Message
    }
    Check (-not $threw) ("返回 1 且前面有组件等重启时不该抛错（抛了：" + $message + "）")
    Check ($rc -eq 2) ("返回 1 且前面有组件等重启时返回码不是 2（实际 " + $rc + "）")
    Check (($script:Actions -join ",") -eq "msiexec,dism,docker-installer") ("调用顺序不对：" + ($script:Actions -join ","))
}

Run-Case "⑨ Get-WslVersion：中文／英文首行都能抓版本号，抓不到就返回 null" {
    Reset-State
    $script:WslOutput = @("WSL 版本: 3.0.5.0", "内核版本: 5.15.146.1-1")
    $script:WslExitCode = 0
    $v1 = & $realGetWslVersion
    Check ($v1 -eq [version]"3.0.5.0") ("第一种输出解析成 " + $v1)

    $script:WslOutput = @("WSL version: 2.1.5.0", "Kernel version: 5.15.146.1-1")
    $v2 = & $realGetWslVersion
    Check ($v2 -eq [version]"2.1.5.0") ("第二种输出解析成 " + $v2)

    $script:WslOutput = @("用法: wsl.exe [选项] [--distribution <Distro>]", "这里没有版本号")
    $v3 = & $realGetWslVersion
    Check ($null -eq $v3) ("第三种输出应是 null（实际 " + $v3 + "）")

    # 真机形态：wsl.exe 往标准输出写 UTF-16 双字节，每个字符后面跟一个 NUL。
    $nulText = ""
    foreach ($ch in "WSL 版本: 3.0.5.0".ToCharArray()) { $nulText = $nulText + ([string]$ch + [string][char]0) }
    $script:WslOutput = @($nulText)
    $v4 = & $realGetWslVersion
    Check ($v4 -eq [version]"3.0.5.0") ("带 NUL 的输出应解析成 3.0.5.0（实际 " + $v4 + "）")
}

Run-Case "⑩ Test-VersionAtLeast：2.1.5 对 2.1.5 真、2.0.9 假、3.0.5.0 真" {
    Check (& $realTestVersionAtLeast ([version]"2.1.5") "2.1.5") "2.1.5 对 2.1.5 不是真"
    Check (-not (& $realTestVersionAtLeast ([version]"2.0.9") "2.1.5")) "2.0.9 对 2.1.5 不是假"
    Check (& $realTestVersionAtLeast ([version]"3.0.5.0") "2.1.5") "3.0.5.0 对 2.1.5 不是真"
}

Run-Case "⑪ Invoke-EnsureDocker：引擎可用不弹权限；没装 Docker Desktop 才弹；已装则直接往下" {
    Reset-State
    $script:EngineUp = $true
    $out = (Invoke-EnsureDocker 6>&1 | Out-String)
    Check ((@($script:Calls | Where-Object { $_ -eq "Invoke-ElevatedPrereq" })).Count -eq 0) "引擎可用时也调了 Invoke-ElevatedPrereq"
    Check ($out -notlike '*欢迎窗口*') "没自动装前置组件，却提示了欢迎窗口"

    Reset-State
    $script:EngineUp = $false
    $script:DDStateQueue = @("not-installed", "installed")
    $script:ElevatedExitCode = 0
    $out = (Invoke-EnsureDocker 6>&1 | Out-String)
    Check ((@($script:Calls | Where-Object { $_ -eq "Invoke-ElevatedPrereq" })).Count -eq 1) "没调 Invoke-ElevatedPrereq"
    Check ($script:Calls -contains "Assert-DockerEngine") "没走到 Assert-DockerEngine"
    Check ($out -like '*欢迎窗口*') "刚自动装完前置组件，没有提示 Docker 欢迎窗口"

    Reset-State
    $script:EngineUp = $false
    $script:DDState = "installed"
    $out = (Invoke-EnsureDocker 6>&1 | Out-String)
    Check ((@($script:Calls | Where-Object { $_ -eq "Invoke-ElevatedPrereq" })).Count -eq 0) "Docker Desktop 已装却调了 Invoke-ElevatedPrereq"
    Check ($script:Calls -contains "Assert-DockerEngine") "没走到 Assert-DockerEngine"
    Check ($out -notlike '*欢迎窗口*') "没自动装前置组件，却提示了欢迎窗口"
}

Run-Case "⑫ 32 位进程就抛错，没调任何安装器" {
    Reset-State
    $script:Is64BitProcess = $false
    $threw = $false
    $message = ""
    try {
        $rc = Invoke-PrereqInstall 6>$null
    } catch {
        $threw = $true
        $message = $_.Exception.Message
    }
    Check $threw "没有抛错"
    Check ($message -like "*32 位*") ("消息里没有「32 位」：" + $message)
    Check ($script:Actions.Count -eq 0) ("调了安装器：" + ($script:Actions -join ","))
}

# 一轮装完后，全新机器上最后一次安装器调用是 Docker 安装器，msiexec 的参数行要从全部调用记录里取
Run-Case "⑬ 安装参数的引号：开关不加引号、只有路径带引号；Docker 参数行恰为裸开关" {
    Reset-State
    $script:Elevated = $true
    $script:WslVersion = $null
    $script:VmpEnabled = $false
    $script:DDStateQueue = @("not-installed", "installed")
    $rc = Invoke-PrereqInstall 6>$null
    $line = ($script:InstallerArgLines | Where-Object { $_.StartsWith('/i ') } | Select-Object -First 1)
    Check ($null -ne $line) "没有调 msiexec"
    Check ($line.StartsWith('/i "')) ("msiexec 参数行没有以 /i 加引号路径开头：" + $line)
    Check ($line.EndsWith('"')) ("msiexec 参数行没有以引号结尾：" + $line)
    Check ($line.Contains('" /qn /norestart /l*v "')) ('msiexec 参数行里没有「" /qn /norestart /l*v "」这段：' + $line)
    Check (-not $line.Contains('"/i"')) ("msiexec 参数行把开关 /i 也加了引号：" + $line)
    Check (-not $line.Contains('"/qn"')) ("msiexec 参数行把开关 /qn 也加了引号：" + $line)
    Check (-not $line.Contains('"/norestart"')) ("msiexec 参数行把开关 /norestart 也加了引号：" + $line)

    Reset-State
    $script:Elevated = $true
    $script:WslVersion = [version]"3.0.5.0"
    $script:VmpEnabled = $true
    $script:DDStateQueue = @("not-installed", "installed")
    $rc = Invoke-PrereqInstall 6>$null
    Check ($script:InstallerArgLine -eq 'install --accept-license --backend=wsl-2') ("Docker 安装器参数行不对：" + $script:InstallerArgLine)
}

Run-Case "⑭ 注册表这一路：有版本就直接返回、没调 wsl.exe；没有就回落到 wsl.exe 输出" {
    Reset-State
    $script:WslRegistryVersion = [version]"3.0.5.0"
    $v1 = & $realGetWslVersion
    Check ($v1 -eq [version]"3.0.5.0") ("注册表这一路应返回 3.0.5.0（实际 " + $v1 + "）")
    Check (-not ($script:Calls -contains "wsl.exe")) "注册表这一路取到版本还调了 wsl.exe"

    Reset-State
    $script:WslRegistryVersion = $null
    $script:WslOutput = @("WSL 版本: 2.1.5.0")
    $script:WslExitCode = 0
    $v2 = & $realGetWslVersion
    Check ($v2 -eq [version]"2.1.5.0") ("回落没从 wsl.exe 输出解析出 2.1.5.0（实际 " + $v2 + "）")
    Check (($script:Calls -join ",") -eq "Get-WslVersionFromRegistry,wsl.exe") ("回落调用顺序不对：" + ($script:Calls -join ","))
}

Run-Case "⑮ Invoke-EnsureDocker：引擎可用、没装 Docker、已装没起，各情形都先调 Set-WslGuiOff" {
    foreach ($engine in @($true, $false)) {
        foreach ($st in @("installed", "not-installed")) {
            Reset-State
            $script:EngineUp = $engine
            $script:DDState = $st
            $script:ElevatedExitCode = 0
            $out = (Invoke-EnsureDocker 6>&1 | Out-String)
            Check ($script:Calls.Count -gt 0) "一个探测都没调"
            Check ($script:Calls[0] -eq "Set-WslGuiOff") ("第一次调用的不是 Set-WslGuiOff：" + ($script:Calls -join ","))
        }
    }
}

Run-Case "⑯ Test-IsWindows10：内部版本 19045 是；22000、22631、Windows 7、缺版本号、读不到都不是" {
    $script:FakeCv = [pscustomobject]@{ CurrentMajorVersionNumber = 10; CurrentBuildNumber = "19045" }
    Check ($true -eq (& $realTestIsWindows10)) "19045 应判成 Windows 10"
    $script:FakeCv = [pscustomobject]@{ CurrentMajorVersionNumber = 10; CurrentBuildNumber = 22000 }
    Check ($false -eq (& $realTestIsWindows10)) "22000 不该判成 Windows 10"
    $script:FakeCv = [pscustomobject]@{ CurrentMajorVersionNumber = 10; CurrentBuildNumber = "22631" }
    Check ($false -eq (& $realTestIsWindows10)) "22631 不该判成 Windows 10"
    $script:FakeCv = [pscustomobject]@{ CurrentMajorVersionNumber = 6; CurrentBuildNumber = "7601" }
    Check ($false -eq (& $realTestIsWindows10)) "Windows 7 不该判成 Windows 10"
    $script:FakeCv = [pscustomobject]@{}
    Check ($false -eq (& $realTestIsWindows10)) "没有版本号不该判成 Windows 10"
    $script:FakeCv = $null
    Check ($false -eq (& $realTestIsWindows10)) "读不到注册表不该判成 Windows 10"
}

Run-Case "⑰ Get-WslConfigWithGuiOff：八种文本各自的结果" {
    $f = $realGetWslConfigWithGuiOff
    $r = & $f ""
    Check (($r.Changed -eq $true) -and ($r.State -eq "appended") -and ($r.Text -eq "[wsl2]`r`nguiApplications=false")) ("空文本：" + $r.State + "｜" + $r.Text)
    $r = & $f "a=1`n"
    Check (($r.Changed -eq $true) -and ($r.State -eq "appended") -and ($r.Text -eq "a=1`n`n[wsl2]`nguiApplications=false")) ("没有 wsl2 段：" + $r.State + "｜" + $r.Text)
    $r = & $f "[wsl2]`r`nmemory=2GB`r`n"
    Check (($r.Changed -eq $true) -and ($r.State -eq "inserted") -and ($r.Text -eq "[wsl2]`r`nmemory=2GB`r`nguiApplications=false`r`n")) ("加进已有段、留 CRLF：" + $r.State + "｜" + $r.Text)
    $r = & $f "[wsl2]`n`n[experimental]`nautoMemoryReclaim=gradual`n"
    Check (($r.Changed -eq $true) -and ($r.State -eq "inserted") -and ($r.Text -eq "[wsl2]`nguiApplications=false`n`n[experimental]`nautoMemoryReclaim=gradual`n")) ("空段加在段头后：" + $r.State + "｜" + $r.Text)
    $r = & $f "[wsl2]`n; 说明`nmemory=2GB`n; 末尾注释`n"
    Check (($r.Changed -eq $true) -and ($r.State -eq "inserted") -and ($r.Text -eq "[wsl2]`n; 说明`nmemory=2GB`nguiApplications=false`n; 末尾注释`n")) ("加在最后一条设置后：" + $r.State + "｜" + $r.Text)
    $r = & $f "[WSL2]`n  GUIAPPLICATIONS = FALSE `n"
    Check (($r.Changed -eq $false) -and ($r.State -eq "already")) ("已是 false：" + $r.State)
    $r = & $f "[wsl2]`nguiApplications=true`n"
    Check (($r.Changed -eq $false) -and ($r.State -eq "has-key")) ("已有别的取值：" + $r.State)
    $r = & $f "[experimental]`nguiApplications=true`n"
    Check (($r.Changed -eq $true) -and ($r.State -eq "appended")) ("别的段里的同名键不算：" + $r.State)
}

Run-Case "⑱ Set-WslGuiOff：Windows 11 不动；Windows 10 建文件／加一行／去 BOM／UTF-16 改 UTF-8／已有别的取值不动／读不了的编码不动" {
    $f = $realSetWslGuiOff
    $dir = Join-Path ([System.IO.Path]::GetTempPath()) ("studio-selftest-wsl-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    $file = Join-Path $dir ".wslconfig"
    $oldProfile = $env:USERPROFILE
    $env:USERPROFILE = $dir
    $utf8 = New-Object System.Text.UTF8Encoding -ArgumentList $false

    $script:IsWin10 = $false
    $s = & $f 6>$null
    Check (($s -eq "skip") -and ($false -eq (Test-Path -LiteralPath $file))) ("Windows 11 不该动文件：" + $s)

    $script:IsWin10 = $true
    $s = & $f 6>$null
    $bytes = [System.IO.File]::ReadAllBytes($file)
    Check (($s -eq "appended") -and ($utf8.GetString($bytes) -eq "[wsl2]`r`nguiApplications=false")) ("新建文件内容不对：" + $s + "｜" + $utf8.GetString($bytes))
    Check ($bytes[0] -ne 0xEF) "新建文件不该带 BOM"

    [System.IO.File]::WriteAllText($file, "[wsl2]`nmemory=2GB`n", $utf8)
    $s = & $f 6>$null
    Check (($s -eq "inserted") -and ($utf8.GetString([System.IO.File]::ReadAllBytes($file)) -eq "[wsl2]`nmemory=2GB`nguiApplications=false`n")) ("加一行不对：" + $s)

    [System.IO.File]::WriteAllText($file, "[wsl2]`r`nmemory=2GB`r`n", (New-Object System.Text.UTF8Encoding -ArgumentList $true))
    $s = & $f 6>$null
    $bytes = [System.IO.File]::ReadAllBytes($file)
    Check (($s -eq "inserted") -and ($bytes[0] -eq 0x5B) -and ($utf8.GetString($bytes) -eq "[wsl2]`r`nmemory=2GB`r`nguiApplications=false`r`n")) ("带 BOM 的文件改完不对：" + $s)

    [System.IO.File]::WriteAllText($file, "[wsl2]`nmemory=2GB`n", [System.Text.Encoding]::Unicode)
    $s = & $f 6>$null
    $bytes = [System.IO.File]::ReadAllBytes($file)
    Check (($s -eq "inserted") -and ($bytes[0] -eq 0x5B) -and ($utf8.GetString($bytes) -eq "[wsl2]`nmemory=2GB`nguiApplications=false`n")) ("UTF-16 文件改完不对：" + $s)

    [System.IO.File]::WriteAllText($file, "[wsl2]`nguiApplications=true`n", $utf8)
    $before = [System.BitConverter]::ToString([System.IO.File]::ReadAllBytes($file))
    $s = & $f 6>$null
    $after = [System.BitConverter]::ToString([System.IO.File]::ReadAllBytes($file))
    Check (($s -eq "has-key") -and ($before -eq $after)) ("已有别的取值时不该动文件：" + $s)

    [System.IO.File]::WriteAllBytes($file, [byte[]](0x23, 0x20, 0xD6, 0xD0, 0xCE, 0xC4, 0x0A, 0x5B, 0x77, 0x73, 0x6C, 0x32, 0x5D, 0x0A, 0x6D, 0x65, 0x6D, 0x6F, 0x72, 0x79, 0x3D, 0x32, 0x47, 0x42, 0x0A))
    $before = [System.BitConverter]::ToString([System.IO.File]::ReadAllBytes($file))
    $s = & $f 6>$null
    $after = [System.BitConverter]::ToString([System.IO.File]::ReadAllBytes($file))
    Check (($s -eq "error") -and ($before -eq $after)) ("读不了的编码不该动文件：" + $s)

    $env:USERPROFILE = $oldProfile
    Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
}


# ── 五之一、第 46 班 W1 新增：Get-DockerDesktopState 四现场与登记修法 ──
Run-Case "⑲ Get-DockerDesktopState：登记好 installed／登记缺文件齐 broken-reg／登记指错 broken-reg／全缺 not-installed／按用户 per-user，依据字段都对" {
    $f = $realGetDockerDesktopState
    $pf = Join-Path $script:TempDir ("pf-" + [System.Guid]::NewGuid().ToString("N"))
    $local = Join-Path $script:TempDir ("lo-" + [System.Guid]::NewGuid().ToString("N"))
    $dir = Join-Path $script:TempDir ("dd1-" + [System.Guid]::NewGuid().ToString("N"))
    $env:ProgramFiles = $pf
    $env:LOCALAPPDATA = $local

    # 登记指向的目录里后端在 → installed
    New-Item -ItemType File -Force -Path (Join-Path $dir "resources\com.docker.backend.exe") | Out-Null
    $script:FakeReg = @{ "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Docker Desktop" = [pscustomobject]@{ InstallLocation = $dir } }
    $r = & $f
    Check (($r.State -eq "installed") -and ($r.InstallDir -eq $dir) -and $r.BackendPresent) ("登记好应判 installed（实际 " + $r.State + "／" + $r.InstallDir + "）")
    Check ($r.Detail -like "*com.docker.backend.exe*") "Detail 应提到后端文件"

    # 登记缺、Program Files 程序文件齐 → broken-reg
    $script:FakeReg = @{}
    New-Item -ItemType File -Force -Path (Join-Path $pf "Docker\Docker\Docker Desktop.exe") | Out-Null
    New-Item -ItemType File -Force -Path (Join-Path $pf "Docker\Docker\resources\com.docker.backend.exe") | Out-Null
    $r = & $f
    Check (($r.State -eq "broken-reg") -and ($r.InstallDir -eq (Join-Path $pf "Docker\Docker"))) ("登记缺文件齐应判 broken-reg（实际 " + $r.State + "／" + $r.InstallDir + "）")

    # 登记指错（AppPath 被写成程序文件路径，排障流水第 3 条那种写法）→ broken-reg
    $script:FakeReg = @{ "HKLM:\SOFTWARE\Docker Inc.\Docker Desktop" = [pscustomobject]@{ AppPath = (Join-Path $pf "Docker\Docker\Docker Desktop.exe") } }
    $r = & $f
    Check ($r.State -eq "broken-reg") ("AppPath 写成程序文件应判 broken-reg（实际 " + $r.State + "）")

    # 登记缺、文件缺 → not-installed
    $script:FakeReg = @{}
    Remove-Item -LiteralPath (Join-Path $pf "Docker\Docker\Docker Desktop.exe") -Force
    Remove-Item -LiteralPath (Join-Path $pf "Docker\Docker\resources\com.docker.backend.exe") -Force
    $r = & $f
    Check ($r.State -eq "not-installed") ("登记缺文件缺应判 not-installed（实际 " + $r.State + "）")

    # 按用户：只有启动器（后端缺）→ per-user 且 BackendPresent 假
    $pudir = Join-Path $local "Programs\DockerDesktop"
    New-Item -ItemType File -Force -Path (Join-Path $pudir "Docker Desktop.exe") | Out-Null
    $r = & $f
    Check (($r.State -eq "per-user") -and (-not $r.BackendPresent)) ("应判 per-user 且后端缺（实际 " + $r.State + "）")

    # 按用户装齐 → per-user 且 BackendPresent 真
    New-Item -ItemType File -Force -Path (Join-Path $pudir "resources\com.docker.backend.exe") | Out-Null
    $r = & $f
    Check (($r.State -eq "per-user") -and $r.BackendPresent) "按用户装齐应 per-user 且后端在"

    # 登记好的机器上有按用户残留：按登记算（启动器先读登记）
    $script:FakeReg = @{ "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Docker Desktop" = [pscustomobject]@{ InstallLocation = $dir } }
    $r = & $f
    Check (($r.State -eq "installed") -and ($r.InstallDir -eq $dir)) "登记应优先于按用户残留"

    $env:ProgramFiles = "/fake/Program Files"
    Remove-Item Env:LOCALAPPDATA -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $pf -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $local -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
}

Run-Case "⑳ prereq [4/5]：登记坏了补登记（reg add＋reg query 核）不重装；补不成抛错带日志路径" {
    Reset-State
    $Command = "prereq"
    $script:Elevated = $true
    $script:WslVersion = [version]"3.0.5.0"
    $script:VmpEnabled = $true
    $script:DDState = "broken-reg"
    $script:RegAddOk = $true
    $script:RegQueryOutput = @("HKLM\SOFTWARE\Docker Inc.\Docker Desktop", ("    AppPath    REG_SZ    " + $script:DDInstallDir))
    $rc = Invoke-PrereqInstall 6>$null
    Check ($rc -eq 0) ("返回码不是 0（实际 " + $rc + "）")
    Check (-not ($script:Actions -contains "docker-installer")) "登记坏了不该重装"
    Check ((@($script:Calls | Where-Object { $_ -eq "reg" })).Count -ge 2) ("reg add＋query 都该调（实际 " + (($script:Calls | Where-Object { $_ -eq "reg" }) -join ",") + "）")

    Reset-State
    $Command = "prereq"
    $script:Elevated = $true
    $script:WslVersion = [version]"3.0.5.0"
    $script:VmpEnabled = $true
    $script:DDState = "broken-reg"
    $script:RegAddOk = $false
    $threw = $false
    $message = ""
    try { $rc = Invoke-PrereqInstall 6>$null } catch { $threw = $true; $message = $_.Exception.Message }
    Check $threw "补登记失败该抛错"
    Check ($message -like "*Docker Desktop.exe.log*") ("消息里没有日志路径：" + $message)
}

Run-Case "㉑ prereq [4/5]：装完再核登记，登记没落好就抛错（消息带返回码、登记明细、日志路径）" {
    Reset-State
    $Command = "prereq"
    $script:Elevated = $true
    $script:WslVersion = [version]"3.0.5.0"
    $script:VmpEnabled = $true
    $script:DDStateQueue = @("not-installed", "broken-reg")
    $script:InstallerExitCode = 0
    $threw = $false
    $message = ""
    try { $rc = Invoke-PrereqInstall 6>$null } catch { $threw = $true; $message = $_.Exception.Message }
    Check $threw "装完登记还没落好该抛错"
    Check ($message -like "*安装登记没有落好*") ("消息不对：" + $message)
    Check ($message -like "*返回码 0*") ("消息里应有安装程序返回码：" + $message)
    Check ($message -like "*Docker Desktop.exe.log*") "消息里应有日志路径"
}

Run-Case "㉒ per-user：能用就跳过整机安装；用不了在 prereq 与 start 两条路都指路「设置 → 应用」" {
    Reset-State
    $Command = "prereq"
    $script:Elevated = $true
    $script:WslVersion = [version]"3.0.5.0"
    $script:VmpEnabled = $true
    $script:DDState = "per-user"
    $script:DDBackendPresent = $true
    $rc = Invoke-PrereqInstall 6>$null
    Check ($rc -eq 0) ("per-user 可用应返回 0（实际 " + $rc + "）")
    Check (-not ($script:Actions -contains "docker-installer")) "per-user 可用不该整机安装"

    Reset-State
    $Command = "prereq"
    $script:Elevated = $true
    $script:WslVersion = [version]"3.0.5.0"
    $script:VmpEnabled = $true
    $script:DDState = "per-user"
    $script:DDBackendPresent = $false
    $threw = $false
    $message = ""
    try { $rc = Invoke-PrereqInstall 6>$null } catch { $threw = $true; $message = $_.Exception.Message }
    Check $threw "per-user 用不了该抛错"
    Check ($message -like "*设置 → 应用*") ("消息不对：" + $message)

    Reset-State
    $Command = "start"
    $script:EngineUp = $false
    $script:DDState = "per-user"
    $script:DDBackendPresent = $false
    $threw = $false
    $message = ""
    try { $out = (Invoke-EnsureDocker 6>&1 | Out-String) } catch { $threw = $true; $message = $_.Exception.Message }
    Check $threw "start 路 per-user 用不了该停（Fail 桩 throw）"
    Check ($message -like "*设置 → 应用*") ("start 路消息不对：" + $message)
    Check (-not ($script:Calls -contains "Invoke-ElevatedPrereq")) "per-user 用不了不该弹提权"
}

Run-Case "㉓ broken-reg 非管理员窗口：install.bat 走提权补登记并继续；start.bat 指路 install.bat 不自己修" {
    Reset-State
    $Command = "install"
    $script:EngineUp = $false
    $script:DDState = "broken-reg"
    $script:ElevatedExitCode = 0
    $out = (Invoke-EnsureDocker 6>&1 | Out-String)
    Check ((@($script:Calls | Where-Object { $_ -eq "Invoke-ElevatedPrereq" })).Count -eq 1) "install 路该调一次提权前置件"
    Check ($out -like "*已补好 Docker Desktop 的安装登记*") ("没提示补好登记。输出：" + $out)
    Check ($out -like "*安装登记坏了，需要管理员权限修一下*") ("提权前没按现场说（应印新开场白）。输出：" + $out)
    Check ($out -notlike "*这台电脑还没有安装 Docker*") ("补登记现场不该印首装那句开场白。输出：" + $out)
    Check ($script:ElevatedOpening -like "*安装登记坏了，需要管理员权限修一下*") ("传给提权函数的开场白不对：" + $script:ElevatedOpening)
    Check ($script:Calls -contains "Assert-DockerEngine") "没走到 Assert-DockerEngine"

    Reset-State
    $Command = "start"
    $script:EngineUp = $false
    $script:DDState = "broken-reg"
    $threw = $false
    $message = ""
    try { $out = (Invoke-EnsureDocker 6>&1 | Out-String) } catch { $threw = $true; $message = $_.Exception.Message }
    Check $threw "start 路遇 broken-reg 该停（Fail 桩 throw）"
    Check ($message -like "*请以管理员身份运行一次 install.bat*") ("消息不对：" + $message)
    Check (-not ($script:Calls -contains "Invoke-ElevatedPrereq")) "start 路不该弹提权"
}

Run-Case "㉔ Start-DockerDesktop：installed 从登记目录起、per-user 从按用户目录起，不再只看 Program Files" {
    $dir = Join-Path $script:TempDir ("sd1-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType File -Force -Path (Join-Path $dir "Docker Desktop.exe") | Out-Null
    Reset-State
    $script:DDState = "installed"
    $script:DDInstallDir = $dir
    $script:EngineUp = $false
    $null = Start-DockerDesktop
    Check ($script:StartedExe -eq (Join-Path $dir "Docker Desktop.exe")) ("installed 应从登记目录起（实际 " + $script:StartedExe + "）")

    $pu = Join-Path $script:TempDir ("sd2-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType File -Force -Path (Join-Path $pu "Programs\DockerDesktop\Docker Desktop.exe") | Out-Null
    Reset-State
    $script:DDState = "per-user"
    $script:EngineUp = $false
    $env:LOCALAPPDATA = $pu
    $null = Start-DockerDesktop
    Check ($script:StartedExe -eq (Join-Path (Join-Path $pu "Programs\DockerDesktop") "Docker Desktop.exe")) ("per-user 应从按用户目录起（实际 " + $script:StartedExe + "）")

    Remove-Item Env:LOCALAPPDATA -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $pu -Recurse -Force -ErrorAction SilentlyContinue
}

# ── 队长加验两例（veda 938f9b3b 2026-12-09 首验反向验证所写，补做工单任务 1 照抄入库；例号 ㉕㉖）
Run-Case "㉕ 队长加验：四处登记各读一处都能判 installed；整机目录只剩启动器＝not-installed；登记指向没有后端的目录不算 installed" {
    $f = $realGetDockerDesktopState
    $pf = Join-Path $script:TempDir ("lpf-" + [System.Guid]::NewGuid().ToString("N"))
    $dir = Join-Path $script:TempDir ("ldd-" + [System.Guid]::NewGuid().ToString("N"))
    $env:ProgramFiles = $pf
    Remove-Item Env:LOCALAPPDATA -ErrorAction SilentlyContinue
    New-Item -ItemType File -Force -Path (Join-Path $dir "resources\com.docker.backend.exe") | Out-Null
    $keys = @(
        "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Docker Desktop",
        "HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Docker Desktop",
        "HKLM:\SOFTWARE\Docker Inc.\Docker Desktop",
        "HKCU:\SOFTWARE\Docker Inc.\Docker Desktop"
    )
    $vals = @("InstallLocation", "InstallLocation", "AppPath", "AppPath")
    for ($i = 0; $i -lt 4; $i++) {
        if ($vals[$i] -eq "InstallLocation") {
            $script:FakeReg = @{ $keys[$i] = [pscustomobject]@{ InstallLocation = $dir } }
        } else {
            $script:FakeReg = @{ $keys[$i] = [pscustomobject]@{ AppPath = $dir } }
        }
        $r = & $f
        Check (($r.State -eq "installed") -and ($r.InstallDir -eq $dir)) ("第 " + ($i + 1) + " 处登记（" + $keys[$i] + " 的 " + $vals[$i] + "）应判 installed（实际 " + $r.State + "／" + $r.InstallDir + "）")
    }

    $script:FakeReg = @{}
    New-Item -ItemType File -Force -Path (Join-Path $pf "Docker\Docker\Docker Desktop.exe") | Out-Null
    $r = & $f
    Check ($r.State -eq "not-installed") ("整机目录只剩启动器、后端缺、无登记应判 not-installed（实际 " + $r.State + "）")
    Check (-not $r.BackendPresent) "只剩启动器时 BackendPresent 应为假"

    New-Item -ItemType File -Force -Path (Join-Path $pf "Docker\Docker\resources\com.docker.backend.exe") | Out-Null
    $r = & $f
    Check (($r.State -eq "broken-reg") -and ($r.InstallDir -eq (Join-Path $pf "Docker\Docker"))) ("无登记、整机文件齐应判 broken-reg（实际 " + $r.State + "）")

    $script:FakeReg = @{ "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Docker Desktop" = [pscustomobject]@{ InstallLocation = (Join-Path $script:TempDir "no-such-dir") } }
    $r = & $f
    Check ($r.State -eq "broken-reg") ("登记指向没有后端的目录、整机文件齐应判 broken-reg（实际 " + $r.State + "）")

    Remove-Item -LiteralPath (Join-Path $pf "Docker\Docker\resources\com.docker.backend.exe") -Force
    $r = & $f
    Check ($r.State -eq "not-installed") ("登记指向没有后端的目录、整机只剩启动器应判 not-installed（实际 " + $r.State + "）")

    $env:ProgramFiles = "/fake/Program Files"
    Remove-Item -LiteralPath $pf -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
}

Run-Case "㉖ 队长加验：补登记时 reg add 成功但 reg query 核出来不是那个目录 → 没补成，抛错" {
    Reset-State
    $Command = "prereq"
    $script:Elevated = $true
    $script:WslVersion = [version]"3.0.5.0"
    $script:VmpEnabled = $true
    $script:DDState = "broken-reg"
    $script:RegAddOk = $true
    $script:RegQueryOutput = @("    AppPath    REG_SZ    C:\somewhere\else")
    $threw = $false
    $message = ""
    try { $rc = Invoke-PrereqInstall 6>$null } catch { $threw = $true; $message = $_.Exception.Message }
    Check $threw "核出来不对该抛错"
    Check ($message -like "*补登记没成功*") ("消息不对：" + $message)
    Check (-not ($script:Actions -contains "docker-installer")) "不该去重装"

    # reg add 没写进去（返回码非 0）、可查回的却是对的：也算没补成（只靠查返回码这一道拦）
    Reset-State
    $Command = "prereq"
    $script:Elevated = $true
    $script:WslVersion = [version]"3.0.5.0"
    $script:VmpEnabled = $true
    $script:DDState = "broken-reg"
    $script:RegAddOk = $false
    $script:RegQueryOutput = @("    AppPath    REG_SZ    " + $script:DDInstallDir)
    $threw = $false
    $message = ""
    try { $rc = Invoke-PrereqInstall 6>$null } catch { $threw = $true; $message = $_.Exception.Message }
    Check $threw "reg add 返回码非 0 该抛错，哪怕查回来的是对的"
    Check ($message -like "*补登记没成功*") ("消息不对：" + $message)
}

# ── 队长加验二（veda 938f9b3b 2026-12-09；钉「提权前开场白」的两选一逻辑与没装好那条路的原句）──
Run-Case "㉗ Invoke-ElevatedPrereq 开场白：不传＝印首装原句；传了＝只印传入的那句；没装好那条路（install、非管理员）不传开场白" {
    # 印哪句的逻辑在真函数本体里（桩只回放传入的开场白）：这里调真函数；Start-Process 已被顶替，不会真弹提权。
    $out = (& $realInvokeElevatedPrereq 6>&1 | Out-String)
    Check ($out -like "*这台电脑还没有安装 Docker。安装包里自带了所需的 Docker Desktop 和 WSL，接下来自动安装。*") ("不传开场白应印首装原句。输出：" + $out)
    $out2 = (& $realInvokeElevatedPrereq -Opening "测试开场白甲" 6>&1 | Out-String)
    Check (($out2 -like "*测试开场白甲*") -and ($out2 -notlike "*这台电脑还没有安装 Docker*")) ("传了开场白应只印传入的那句。输出：" + $out2)
    $spCount = (@($script:Calls | Where-Object { $_ -eq "Start-Process" })).Count
    Check ($spCount -eq 2) ("两次都该去开管理员窗口（实际 Start-Process 调了 " + $spCount + " 次）")

    # 调用处：没装好那条路不许传补登记那句、也不该印它
    Reset-State
    $Command = "install"
    $script:EngineUp = $false
    $script:DDState = "not-installed"
    $script:ElevatedExitCode = 0
    $out3 = (Invoke-EnsureDocker 6>&1 | Out-String)
    Check ($script:ElevatedOpening -eq "") ("没装好那条路不该传开场白（实际：" + $script:ElevatedOpening + "）")
    Check ($out3 -notlike "*安装登记坏了*") ("没装好那条路不该印补登记那句。输出：" + $out3)
    Check ($out3 -like "*Docker 第一次启动会弹出它自己的欢迎窗口*") "首装后面那句欢迎窗口提示该在"
}

# ── 六、收尾 ──────────────────────────────────────────────────────────
Remove-Item -LiteralPath $script:TempDir -Recurse -Force -ErrorAction SilentlyContinue
if ($script:Failures -gt 0) {
    Write-Host ("自测不过：" + $script:Failures + " 处不符。")
    exit 1
}
Write-Host "自测全过。"
exit 0
