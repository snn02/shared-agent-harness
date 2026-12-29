param(
    [string]$Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path,
    [switch]$Online
)

$ErrorActionPreference = 'Stop'
$scratch = Join-Path $Root ('dist\test-scratch\optional ingest ' + [guid]::NewGuid().ToString('N'))
$package = Join-Path $scratch 'package'
$profilePath = Join-Path $scratch 'test profile'
$skill = Join-Path $profilePath '.agents\skills\document-ingest'
$ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$oldPath = $env:PATH

function Invoke-TestInstall([string]$Mode, [int]$Expected, [string]$Pattern) {
    $options = @('-NoProfile', '-File', (Join-Path $package 'install.ps1'), '-ProfileRoot', $profilePath, '-SelectApps', 'Claude')
    $answers = @()
    switch ($Mode) {
        'decline' { $answers = @('', 'YES') }
        'cancel' { $answers = @('yes', 'yes', 'no') }
        'invalid' { $options += @('-Apply', '-Accept', '-InstallIngestDependencies') }
        'accept' { $answers = @('yes', '', 'YES') }
        'foreign' { $answers = @('yes', 'yes', 'YES') }
        'automatic' { $options += @('-Apply', '-Accept') }
        'online' { $options += @('-Apply', '-Accept', '-InstallDocumentIngest') }
        'badzip' {
            # Simulate a corrupted response without changing the shipped installer.
            $options = @('-NoProfile', '-File', (Join-Path $scratch 'corrupt.ps1'))
        }
    }
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $output = $answers | & $ps @options 2>&1 }
    finally { $ErrorActionPreference = $prev }
    $code = $LASTEXITCODE
    $text = $output -join "`n"
    if ($code -ne $Expected -or $text -notmatch $Pattern) {
        throw "$Mode exit $code. Output: $text"
    }
    if ($Mode -in 'accept','online','automatic','decline' -and $text -match 'document-ingest dependencies:') { throw 'Unexpected dependency setup' }
    if ($Mode -in 'decline','automatic' -and $text -match 'Download:') { throw 'Unexpected download' }
    if (@(Get-ChildItem -LiteralPath (Join-Path $profilePath '.agents') -Filter '.ingest-stage-*' -Force -ErrorAction SilentlyContinue).Count) {
        throw 'Staging folder left behind'
    }
}

try {
    $build = Join-Path $scratch 'build'
    $bin = Join-Path $scratch 'bin'
    New-Item -ItemType Directory -Path $bin, $profilePath -Force | Out-Null
    & (Join-Path $Root 'tools\build-windows-release.ps1') -OutputDirectory $build | Out-Null
    $zip = Get-ChildItem -LiteralPath $build -Filter '*.zip'
    Expand-Archive -LiteralPath $zip.FullName -DestinationPath $package
    [IO.File]::WriteAllText((Join-Path $bin 'claude.cmd'), "@echo off`r`necho Claude Code 2.1.268`r`n")
    $env:PATH = "$bin;$PSHOME;C:\Windows\System32;C:\Windows"
    [IO.File]::WriteAllText((Join-Path $scratch 'corrupt.ps1'), @'
function Invoke-WebRequest {
    param([switch]$UseBasicParsing, $Uri, $TimeoutSec, $OutFile)
    [IO.File]::WriteAllText($OutFile, 'not a release')
}
& "$PSScriptRoot\package\install.ps1" -ProfileRoot "$PSScriptRoot\test profile" -SelectApps Claude -Apply -Accept -InstallDocumentIngest
exit $LASTEXITCODE
'@)
    Invoke-TestInstall invalid 1 'Use -InstallIngestDependencies'
    Invoke-TestInstall cancel 0 'Cancelled'
    if (Test-Path -LiteralPath "$profilePath\.agents") { throw 'Cancellation wrote files' }
    Invoke-TestInstall decline 0 'Claude: connected'
    Invoke-TestInstall automatic 0 'Claude: already'
    Invoke-TestInstall badzip 2 'SHA-256 mismatch'
    if ((Test-Path -LiteralPath $skill) -or -not (Test-Path -LiteralPath "$profilePath\.agents\AGENTS.md")) {
        throw 'Decline or invalid download changed the wrong files'
    }
    if ($Online) {
        Invoke-TestInstall accept 0 'document-ingest v0\.1\.0: installed'
        foreach ($file in 'SKILL.md', 'scripts\ingest.py', 'scripts\setup-runtime.ps1', 'scripts\requirements.txt') {
            if (-not (Test-Path -LiteralPath "$skill\$file" -PathType Leaf)) { throw "Missing $file" }
        }
        Invoke-TestInstall online 0 'already installed'
        Invoke-TestInstall foreign 2 'Dependency setup is only available for the current Windows user'
        if (-not (Test-Path -LiteralPath "$skill\SKILL.md")) { throw 'Dependency failure removed skill' }
        Add-Content -LiteralPath "$skill\SKILL.md" -Value 'Local edit'
        $hash = (Get-FileHash -LiteralPath "$skill\SKILL.md").Hash
        Invoke-TestInstall online 2 'conflict'
        Invoke-TestInstall decline 0 'Claude: already'
        if ((Get-FileHash -LiteralPath "$skill\SKILL.md").Hash -ne $hash) { throw 'Local edit lost' }
    }
    Write-Output "DocumentIngest.Tests: PASS (online: $Online)"
}
finally {
    $env:PATH = $oldPath
    $resolved = [IO.Path]::GetFullPath($scratch)
    $base = [IO.Path]::GetFullPath((Join-Path $Root 'dist\test-scratch'))
    if ($resolved.StartsWith($base + '\', [StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $resolved)) {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
