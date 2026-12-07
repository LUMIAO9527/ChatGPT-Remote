[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ProfilePath,
    [ValidateSet('start','bridge','status','pair')][string]$Action = 'start',
    [string]$AdapterPath,
    [string]$PythonPath = 'python',
    [ValidateRange(1024,65535)][int]$RuntimePort = 18766,
    [ValidateRange(1024,65535)][int]$BridgePort = 8766,
    [string]$PublicUrl,
    [switch]$FollowAccount
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$profileRoot = [IO.Path]::GetFullPath($ProfilePath)
$homePath = Join-Path $profileRoot 'home'
$bridgeConfig = Join-Path $profileRoot 'bridge.json'
$hostConfig = Join-Path $profileRoot 'desktop-host.json'
$capabilityFile = Join-Path $profileRoot 'runtime-capability'
$bundled = Join-Path $PSScriptRoot 'ChatGPTRemote.Native.exe'
$isPackaged = Test-Path -LiteralPath $bundled -PathType Leaf
$launcher = if ($isPackaged) { $bundled } else { $PythonPath }
$launcherArgs = if ($isPackaged) { @() } else { @('-B', (Join-Path $project 'WindowsAgent\native_launcher.py')) }
if ($FollowAccount -and $Action -ne 'pair') { throw '-FollowAccount requires -Action pair.' }

function Assert-PrivateProfile {
    $item = Get-Item -LiteralPath $profileRoot
    $acl = Get-Acl -LiteralPath $profileRoot
    $currentUser = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier])
    $otherPrincipals = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) |
        Where-Object { $_.AccessControlType -eq 'Allow' -and $_.IdentityReference -ne $currentUser })
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $owner -ne $currentUser -or -not $acl.AreAccessRulesProtected -or $otherPrincipals.Count) {
        throw 'Use a dedicated profile directory owned by the current Windows user.'
    }
}

if ($Action -eq 'start') {
    if ($PSVersionTable.PSVersion.Major -lt 7) { throw 'Starting the desktop requires PowerShell 7.' }
    if (-not $AdapterPath -and $isPackaged) { $AdapterPath = $bundled }
    if (-not $AdapterPath) { throw '-AdapterPath must point to the built Windows desktop adapter.' }
    $adapter = (Get-Item -LiteralPath $AdapterPath).FullName
    if ([IO.Path]::GetExtension($adapter) -ne '.exe') { throw 'The desktop adapter must be an EXE.' }
    $packages = @(Get-AppxPackage -Name OpenAI.Codex | Where-Object PackageFamilyName -eq 'OpenAI.Codex_2p2nqsd0c76g0')
    if ($packages.Count -ne 1) { throw 'Expected one installed official ChatGPT MSIX.' }
    $desktop = Join-Path $packages[0].InstallLocation 'app\ChatGPT.exe'
    $runtime = Join-Path $packages[0].InstallLocation 'app\resources\codex.exe'
    foreach ($binary in @($desktop, $runtime)) {
        if ((Get-AuthenticodeSignature -LiteralPath $binary).Status -ne 'Valid') {
            throw 'The packaged desktop and CLI executable signatures must validate.'
        }
    }
    if ($RuntimePort -eq $BridgePort) { throw 'Choose separate local ports for the app-server and browser bridge.' }

    if (-not (Test-Path -LiteralPath $profileRoot)) {
        [IO.Directory]::CreateDirectory($profileRoot) | Out-Null
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl = Get-Acl -LiteralPath $profileRoot
        $acl.SetAccessRuleProtection($true, $false)
        $acl.SetOwner($identity)
        $acl.SetAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $identity, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
        Set-Acl -LiteralPath $profileRoot -AclObject $acl
    }
    Assert-PrivateProfile

    $utf8 = [Text.UTF8Encoding]::new($false)
    $hostSettings = [ordered]@{schemaVersion=1;realCodexBinary=$runtime;port=$RuntimePort}
    $bridgeSettings = [ordered]@{schemaVersion=1;mode='existing-runtime';endpoint="ws://127.0.0.1:$RuntimePort";
        nativeTokenFile=$capabilityFile;desktopHostStatus=(Join-Path $profileRoot 'desktop-listener.json');
        dataDir=(Join-Path $profileRoot 'bridge');bind='127.0.0.1';port=$BridgePort}
    if ($PublicUrl) { $bridgeSettings.publicUrl = $PublicUrl }
    if ((Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
            Where-Object LocalPort -in $RuntimePort, $BridgePort)) {
        throw 'A requested local port is in use. If this desktop is already running, use -Action bridge.'
    }
    foreach ($name in @('home','profile','sqlite','temp')) {
        $directory = [IO.Directory]::CreateDirectory((Join-Path $profileRoot $name))
        if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'The profile contains a redirected directory.' }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $homePath 'config.toml'))) {
        [IO.File]::WriteAllText((Join-Path $homePath 'config.toml'), "[windows]`nsandbox = `"mxc`"`n", $utf8)
    }
    if (-not (Test-Path -LiteralPath $capabilityFile)) {
        $bytes = [byte[]]::new(48)
        [Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
        $credential = [Convert]::ToBase64String($bytes).Replace('+','-').Replace('/','_').TrimEnd('=')
        $handle = [IO.File]::Open($capabilityFile, 'CreateNew', 'Write', 'None')
        try { $handle.Write([Text.Encoding]::ASCII.GetBytes($credential)) } finally { $handle.Dispose() }
    }
    [IO.File]::WriteAllText($bridgeConfig, ($bridgeSettings | ConvertTo-Json), $utf8)
    & $launcher @launcherArgs plan --config $bridgeConfig | Out-Null
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    [IO.File]::WriteAllText($hostConfig, ($hostSettings | ConvertTo-Json), $utf8)

    $desktopProfile = Join-Path $profileRoot 'profile'
    $start = [Diagnostics.ProcessStartInfo]::new($desktop)
    $start.UseShellExecute = $false
    $start.WorkingDirectory = $profileRoot
    $start.ArgumentList.Add("--user-data-dir=$desktopProfile")
    foreach ($key in @($start.Environment.Keys | Where-Object { $_ -match '^CODEX_' -or $_ -in 'OPENAI_API_KEY','OPENAI_BASE_URL' })) {
        $start.Environment.Remove($key) | Out-Null
    }
    $start.Environment['CODEX_HOME'] = $homePath
    $start.Environment['CODEX_ELECTRON_USER_DATA_PATH'] = $desktopProfile
    $start.Environment['CODEX_SQLITE_HOME'] = Join-Path $profileRoot 'sqlite'
    $start.Environment['CODEX_CLI_PATH'] = $adapter
    $start.Environment['CODEX_TPP_LOCAL_EXECUTOR_CLI_PATH'] = $runtime
    $start.Environment['CHATGPT_REMOTE_DESKTOP_HOST_CONFIG'] = $hostConfig
    $start.Environment['TEMP'] = Join-Path $profileRoot 'temp'
    $start.Environment['TMP'] = $start.Environment['TEMP']
    $instance = [Diagnostics.Process]::Start($start)
    if (-not $instance) { throw 'The isolated desktop did not launch.' }
    $instance.Dispose()
}
else {
    Assert-PrivateProfile
}

$command = if ($Action -in @('start','bridge')) { 'start' } else { $Action }
$arguments = @($launcherArgs) + @($command,'--config',$bridgeConfig)
if ($FollowAccount) { $arguments += '--follow-account' }
& $launcher @arguments
exit $LASTEXITCODE
