[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$BuildDirectory,
    [Parameter(Mandatory)][string]$OutputDirectory,
    [string]$PythonPath = 'python',
    [switch]$BridgeOnly
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$agent = Join-Path $project 'WindowsAgent'
$batch = [IO.Path]::GetFullPath($BuildDirectory)
$output = [IO.Directory]::CreateDirectory([IO.Path]::GetFullPath($OutputDirectory)).FullName
$tempPath = [IO.Directory]::CreateDirectory((Join-Path $batch 'temp')).FullName

$environment = @{ TEMP = $tempPath; TMP = $tempPath; PYINSTALLER_CONFIG_DIR = (Join-Path $batch 'cache') }
$previous = @{}
foreach ($entry in $environment.GetEnumerator()) {
    $previous[$entry.Key] = [Environment]::GetEnvironmentVariable($entry.Key, 'Process')
    [Environment]::SetEnvironmentVariable($entry.Key, $entry.Value, 'Process')
}
try {
    $version = (& $PythonPath -B -c 'import sys; sys.path.insert(0,sys.argv[1]); from app_version import APP_VERSION; print(APP_VERSION)' $agent).Trim()
    if ($LASTEXITCODE -or $version -notmatch '^\d+\.\d+\.\d+$') { throw 'Could not read the project version.' }
    $archive = Join-Path $output "ChatGPTRemote-Native-$version-Windows-x64.zip"
    if (Test-Path -LiteralPath $archive) { throw 'Choose an output directory without an existing archive.' }

    $packageName = 'ChatGPTRemote.Native'
    $dist = Join-Path $batch 'dist'
    $arguments = @(
        '-B','-m','PyInstaller','--noconfirm','--onedir','--console','--name',$packageName,
        '--distpath',$dist,'--workpath',(Join-Path $batch 'work'),'--specpath',$batch,'--paths',$agent
    )
    foreach ($asset in @('native.html','native.js','mobile.css')) {
        $arguments += @('--add-data', ((Join-Path $agent "web\$asset") + ';web'))
    }
    $entry = if ($BridgeOnly) { 'native_launcher.py' } else { 'native_windows_entry.py' }
    $arguments += @('--add-data', ((Join-Path $agent 'assets\rm-mark.svg') + ';assets'), (Join-Path $agent $entry))
    & $PythonPath @arguments
    if ($LASTEXITCODE) { throw 'Native Remote packaging failed.' }

    $package = Join-Path $dist $packageName
    if (-not $BridgeOnly) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Start-NativeRemote.ps1') -Destination $package
        Copy-Item -LiteralPath (Join-Path $project 'docs\WINDOWS-NATIVE-PREVIEW.md') -Destination $package
    }
    Copy-Item -LiteralPath (Join-Path $project 'THIRD_PARTY_NOTICES.md') -Destination $package
    Copy-Item -LiteralPath (Join-Path $project 'LICENSE') -Destination $package
    $reported = (& (Join-Path $package "$packageName.exe") --version).Trim()
    if ($LASTEXITCODE -or $reported -ne $version) { throw 'The packaged launcher version check failed.' }
    Compress-Archive -Path (Join-Path $package '*') -DestinationPath $archive
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash
    Write-Output "$hash  $([IO.Path]::GetFileName($archive))"
}
finally {
    foreach ($entry in $previous.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($entry.Key, $entry.Value, 'Process')
    }
}
