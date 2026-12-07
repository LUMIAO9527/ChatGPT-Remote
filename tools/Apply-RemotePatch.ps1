[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$RepoPath,
    [string]$WorktreePath,
    [string]$BranchName = ('remote/mobile-v3-' + (Get-Date -Format 'yyyyMMdd-HHmmss')),
    [string]$KitPath = $PSScriptRoot
)

# Run the copy at the development kit root, beside BASE_COMMIT.txt and the patch.
# This script creates a new worktree; it never resets an existing worktree.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Get-Command git -ErrorAction Stop | Out-Null
$KitPath = (Resolve-Path -LiteralPath $KitPath).Path
$RepoPath = (Resolve-Path -LiteralPath $RepoPath).Path
$baseFile = Join-Path $KitPath 'BASE_COMMIT.txt'
$patchFile = Join-Path $KitPath 'changes.patch'
$checksumsFile = Join-Path $KitPath 'SHA256SUMS.txt'
foreach ($requiredFile in @($baseFile, $patchFile, $checksumsFile)) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw "Missing development kit file: $requiredFile"
    }
}
$baseCommit = (Get-Content -LiteralPath $baseFile -Raw).Trim()
if ($baseCommit -notmatch '^[0-9a-f]{40}$') { throw 'Invalid BASE_COMMIT.txt.' }

# Validate all files listed in the kit manifest, including the patch and docs.
foreach ($checksumLine in (Get-Content -LiteralPath $checksumsFile)) {
    if ([string]::IsNullOrWhiteSpace($checksumLine)) { continue }
    if ($checksumLine -notmatch '^([0-9a-f]{64})  (.+)$') {
        throw 'Invalid SHA256SUMS.txt line.'
    }
    $expectedHash = $Matches[1]
    $relativeName = $Matches[2]
    if ([IO.Path]::IsPathRooted($relativeName) -or $relativeName -match '(^|[\\/])\.\.([\\/]|$)') {
        throw 'Manifest path escapes the development kit.'
    }
    $checkedFile = Join-Path $KitPath $relativeName
    if (-not (Test-Path -LiteralPath $checkedFile -PathType Leaf)) {
        throw "Missing manifest file: $relativeName"
    }
    $actualHash = (Get-FileHash -LiteralPath $checkedFile -Algorithm SHA256).Hash
    if ($actualHash -ine $expectedHash) { throw "Checksum mismatch: $relativeName" }
}

$insideWorktree = & git -C $RepoPath rev-parse --is-inside-work-tree
if ($LASTEXITCODE -ne 0 -or $insideWorktree -ne 'true') { throw 'RepoPath is not a Git worktree.' }
& git -C $RepoPath cat-file -e ($baseCommit + '^{commit}')
if ($LASTEXITCODE -ne 0) {
    throw 'Base commit is missing. Fetch the authorized upstream repository, then run this script again.'
}
& git check-ref-format --branch $BranchName | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Invalid branch name.' }
& git -C $RepoPath show-ref --verify --quiet ('refs/heads/' + $BranchName)
if ($LASTEXITCODE -eq 0) { throw 'Branch already exists; choose a new BranchName.' }
if ($LASTEXITCODE -ne 1) { throw 'Could not check the branch name.' }
if ([string]::IsNullOrWhiteSpace($WorktreePath)) {
    $repoLeaf = Split-Path -Leaf $RepoPath
    $WorktreePath = Join-Path (Split-Path -Parent $RepoPath) ($repoLeaf + '-remote-mobile-v3')
}
$WorktreePath = [IO.Path]::GetFullPath($WorktreePath)
if (Test-Path -LiteralPath $WorktreePath) { throw 'WorktreePath already exists; choose a new empty location.' }

& git -C $RepoPath worktree add -b $BranchName $WorktreePath $baseCommit
if ($LASTEXITCODE -ne 0) { throw 'Could not create the new worktree.' }
& git -C $WorktreePath apply --check --index $patchFile
if ($LASTEXITCODE -ne 0) {
    throw 'Patch check failed. The new worktree is retained for inspection; the original worktree is unchanged.'
}
& git -C $WorktreePath apply --index $patchFile
if ($LASTEXITCODE -ne 0) {
    throw 'Patch application failed. Inspect the new worktree before continuing.'
}
& git -C $WorktreePath diff --cached --stat
if ($LASTEXITCODE -ne 0) { throw 'Could not inspect the applied patch.' }
Write-Host "Applied and staged in: $WorktreePath"
Write-Host "Branch: $BranchName"
Write-Host 'Read DESKTOP-AI-PROMPT.md and TEST-REPORT.md, then run the documented Windows verification.'
