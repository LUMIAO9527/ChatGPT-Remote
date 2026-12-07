<#
.SYNOPSIS
Read-only Windows discovery for the ChatGPT native-bridge investigation.
.DESCRIPTION
Inspects current-user app packages, selected process metadata, their existing
TCP listeners, and known runtime/socket candidate paths. Does not read auth,
conversation stores, command lines, process memory, or token files; does not
connect to endpoints or start/stop any runtime. Only -Output writes a report.
Candidate existence is never reported as proof that ChatGPT shares a daemon.
#>
[CmdletBinding()]
param(
    [string]$CodexHome,
    [string]$Output,
    [switch]$IncludePaths,
    [switch]$SkipSignatures
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'This diagnostic must run on the target Windows desktop.'
}

$notes = New-Object 'System.Collections.Generic.List[string]'
$processReports = New-Object 'System.Collections.Generic.List[object]'
$packageReports = New-Object 'System.Collections.Generic.List[object]'
$binaryReports = New-Object 'System.Collections.Generic.List[object]'
$listenerReports = New-Object 'System.Collections.Generic.List[object]'
$binarySeen = @{}
$profilePath = [Environment]::GetFolderPath('UserProfile')
$currentSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value

function Format-ReportPath([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) { return $null }
    if ($IncludePaths) { return $Path }
    $prefix = $profilePath.TrimEnd('\')
    if ($Path.Equals($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        return '%USERPROFILE%'
    }
    if ($Path.StartsWith($prefix + '\', [StringComparison]::OrdinalIgnoreCase)) {
        return '%USERPROFILE%' + $Path.Substring($prefix.Length)
    }
    return $Path
}

function Get-BinaryMetadata([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) { return $null }
    try {
        $item = Get-Item -LiteralPath $Path -ErrorAction Stop
        if ($item.PSIsContainer) { return $null }
        $signature = 'not-requested'
        if (-not $SkipSignatures) {
            try { $signature = [string](Get-AuthenticodeSignature -LiteralPath $Path).Status }
            catch { $signature = 'unavailable' }
        }
        return [ordered]@{
            path = Format-ReportPath $item.FullName
            fileVersion = $item.VersionInfo.FileVersion
            productVersion = $item.VersionInfo.ProductVersion
            signatureStatus = $signature
            lengthBytes = $item.Length
            observedOnly = $true
        }
    }
    catch { return [ordered]@{ path = Format-ReportPath $Path; metadataUnavailable = $true } }
}

function Add-RuntimeCandidate([string]$Path, [string]$Source) {
    if ([string]::IsNullOrWhiteSpace($Path)) { return }
    if ($binarySeen.ContainsKey($Path)) { return }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return }
    $binarySeen[$Path] = $true
    $entry = Get-BinaryMetadata $Path
    if ($null -ne $entry) {
        $entry['source'] = $Source
        $entry['proxyCapability'] = 'not-probed'
        $binaryReports.Add($entry)
    }
}

$os = [ordered]@{
    platform = 'Windows'
    kernelVersion = [Environment]::OSVersion.Version.ToString()
    is64BitOperatingSystem = [Environment]::Is64BitOperatingSystem
    powershellVersion = $PSVersionTable.PSVersion.ToString()
}
try {
    $version = Get-CimInstance Win32_OperatingSystem -Property Caption, Version, BuildNumber, OSArchitecture
    $os['caption'] = $version.Caption
    $os['version'] = $version.Version
    $os['buildNumber'] = $version.BuildNumber
    $os['architecture'] = $version.OSArchitecture
}
catch { $notes.Add('Windows CIM version metadata is unavailable.') }

$packages = @()
try {
    # Current user only; no elevation and no all-user package inventory.
    $packages = @(Get-AppxPackage | Where-Object { $_.Name -match '(?i)OpenAI|ChatGPT|Codex' })
    foreach ($package in $packages) {
        $packageReports.Add([ordered]@{
            name = $package.Name
            packageFamilyName = $package.PackageFamilyName
            version = [string]$package.Version
            installLocation = Format-ReportPath $package.InstallLocation
        })
        if (-not [string]::IsNullOrWhiteSpace($package.InstallLocation)) {
            # Bounded search in observed app installations, not the user's home.
            $candidates = @(Get-ChildItem -LiteralPath $package.InstallLocation -Filter 'codex.exe' -File -Recurse -Depth 4 -ErrorAction SilentlyContinue | Select-Object -First 20)
            foreach ($candidate in $candidates) { Add-RuntimeCandidate $candidate.FullName 'observed-app-package' }
        }
    }
}
catch { $notes.Add('Current-user app package discovery is unavailable or incomplete.') }

$processes = @()
try {
    # CommandLine is deliberately not requested. It can contain credentials.
    $processes = @(Get-CimInstance Win32_Process -Filter "Name = 'ChatGPT.exe' OR Name = 'Codex.exe' OR Name = 'codex-app-server.exe'" -Property Name, ProcessId, ParentProcessId, ExecutablePath)
    foreach ($process in $processes) {
        $processReports.Add([ordered]@{
            name = $process.Name
            pid = $process.ProcessId
            parentPid = $process.ParentProcessId
            executable = Get-BinaryMetadata $process.ExecutablePath
            desktopRuntimeSharing = 'unverified'
        })
        if ($process.Name -ieq 'codex.exe') {
            Add-RuntimeCandidate $process.ExecutablePath 'running-process'
        }
        if (-not [string]::IsNullOrWhiteSpace($process.ExecutablePath)) {
            $parent = Split-Path -Parent $process.ExecutablePath
            foreach ($relative in @('codex.exe', 'resources\codex.exe', 'resources\bin\codex.exe')) {
                Add-RuntimeCandidate (Join-Path $parent $relative) 'adjacent-to-running-process'
            }
        }
    }
}
catch { $notes.Add('Selected process metadata is unavailable or incomplete.') }

try {
    $selectedPids = @($processes | ForEach-Object { [uint32]$_.ProcessId })
    if ($selectedPids.Count -gt 0) {
        foreach ($listener in @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object { $selectedPids -contains $_.OwningProcess })) {
            $listenerReports.Add([ordered]@{
                pid = $listener.OwningProcess
                localAddress = $listener.LocalAddress
                localPort = $listener.LocalPort
                protocol = 'unknown-tcp-listener'
                websocketVerified = $false
                desktopRuntimeSharing = 'unverified'
            })
        }
    }
}
catch { $notes.Add('Selected process TCP listener discovery is unavailable; no port scan was attempted.') }

if ([string]::IsNullOrWhiteSpace($CodexHome)) {
    $CodexHome = Join-Path $profilePath '.codex'
    $homeSource = 'default-candidate-only'
}
else {
    $CodexHome = [IO.Path]::GetFullPath($CodexHome)
    $homeSource = 'explicit-argument'
}
foreach ($relative in @('packages\app-server-daemon\current\bin\codex.exe', 'packages\standalone\current\bin\codex.exe')) {
    Add-RuntimeCandidate (Join-Path $CodexHome $relative) 'documented-managed-package-path'
}
try {
    $onPath = @(Get-Command 'codex.exe' -CommandType Application -All -ErrorAction SilentlyContinue | Select-Object -First 5)
    foreach ($command in $onPath) { Add-RuntimeCandidate $command.Source 'path-executable-only' }
}
catch { $notes.Add('Native codex.exe was not discoverable on PATH.') }

$socketDirectory = Join-Path $CodexHome 'app-server-control'
$socketPath = Join-Path $socketDirectory 'app-server-control.sock'
$socket = [ordered]@{
    path = Format-ReportPath $socketPath
    exists = Test-Path -LiteralPath $socketPath -PathType Leaf
    transport = 'websocket-over-af-unix-candidate'
    source = $homeSource
    inputPathUtf8BytesIncludingTerminator = [Text.Encoding]::UTF8.GetByteCount($socketPath) + 1
    canonicalPathVerified = $false
    maximumCanonicalAddressBytesIncludingTerminator = 108
    peerIdentityVerified = $false
    endpointReachable = 'not-probed'
    desktopRuntimeSharing = 'unverified'
}
if (Test-Path -LiteralPath $socketDirectory -PathType Container) {
    try {
        $directory = Get-Item -LiteralPath $socketDirectory
        $acl = Get-Acl -LiteralPath $socketDirectory
        $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
        $socket['directoryEvidence'] = [ordered]@{
            isReparsePoint = [bool]($directory.Attributes -band [IO.FileAttributes]::ReparsePoint)
            ownerMatchesCurrentUser = ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -eq $currentSid)
            daclProtected = $acl.AreAccessRulesProtected
            accessRuleCount = $rules.Count
            rulesForOtherPrincipals = @($rules | Where-Object { $_.IdentityReference.Value -ne $currentSid }).Count
            securityValidation = 'partial-metadata-only'
        }
    }
    catch { $notes.Add('Socket directory ACL metadata is unavailable; it was not modified.') }
}

$notes.Add('A listener, socket file, process name, or successful initialize alone cannot prove that the Windows desktop shares this runtime.')
$notes.Add('The standard daemon socket speaks WebSocket, not JSON-lines. The bridge supports an explicit official byte-proxy executable and socket path.')
$notes.Add('For a custom home use -CodexHome explicitly; default-path absence does not prove that the desktop exposes no endpoint.')
$report = [ordered]@{
    schemaVersion = 1
    generatedAtUtc = [DateTime]::UtcNow.ToString('o')
    platform = $os
    pathsIncluded = [bool]$IncludePaths
    appPackages = @($packageReports.ToArray())
    processes = @($processReports.ToArray())
    runtimeCandidates = @($binaryReports.ToArray())
    tcpListeners = @($listenerReports.ToArray())
    controlSocket = $socket
    desktopRuntimeSharing = 'unverified'
    notes = @($notes.ToArray())
}
$json = $report | ConvertTo-Json -Depth 9
if (-not [string]::IsNullOrWhiteSpace($Output)) {
    $destination = [IO.Path]::GetFullPath($Output)
    [IO.File]::WriteAllText($destination, $json, [Text.UTF8Encoding]::new($false))
}
$json
