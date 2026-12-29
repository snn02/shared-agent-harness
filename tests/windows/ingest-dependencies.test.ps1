param([string]$Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path)

$ErrorActionPreference = 'Stop'
$scratch = Join-Path $Root ('dist\test-scratch\dependency checks ' + [guid]::NewGuid().ToString('N'))
$oldLocal = $env:LOCALAPPDATA
$oldPrograms = $env:ProgramFiles
$helper = Join-Path $Root 'distribution\windows\ingest-dependencies.ps1'

function Expect-Error([scriptblock]$Action, [string]$Pattern) {
    try { & $Action | Out-Null }
    catch {
        if ($_.Exception.Message -notmatch $Pattern) { throw }
        return
    }
    throw "Expected error matching $Pattern"
}

try {
    New-Item -ItemType Directory -Path $scratch | Out-Null
    $env:LOCALAPPDATA = $scratch
    $env:ProgramFiles = $scratch
    . $helper
    # Exercise verification with local bytes. Never run a real installer in unit tests.
    function Start-Process { throw 'Unexpected process launch' }
    function Invoke-WebRequest {
        param([switch]$UseBasicParsing, $Uri, $OutFile, $TimeoutSec)
        [IO.File]::WriteAllText($OutFile, 'abc')
    }
    $sample = Join-Path $scratch 'test.bin'
    Expect-Error { Get-VerifiedDownload 'test' $sample ('0' * 64) } 'SHA-256 mismatch'
    Get-VerifiedDownload 'test' $sample 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
    Expect-Error { Install-IngestDependencies $scratch $scratch } 'current Windows user'

    # Simulate a clean x64 machine. Probe arguments up to the installer boundary.
    & {
        function Test-Path { param($LiteralPath, $PathType) return $false }
        function Get-Command { param($CommandType, [switch]$All, $ErrorAction) }
        function Test-IngestPython { return $false }
        function Assert-SafeTarget { }
        function Get-VerifiedDownload([string]$Uri, [string]$File, [string]$Sha256) {
            if ($Uri -notmatch '^https://(www\.python\.org/ftp/python/|github\.com/tesseract-ocr/tesseract/releases/download/)' -or
                $Sha256 -notmatch '^[a-f0-9]{64}$' -or -not $File.StartsWith($scratch + '\')) {
                throw 'Unexpected download settings'
            }
        }
        function Invoke-DependencyInstaller([string]$File, [string[]]$Options) {
            if ($File -like '*python*.exe' -and $Options -contains 'InstallAllUsers=0' -and
                $Options -contains 'PrependPath=0' -and $Options -contains 'Include_pip=1') { throw 'Python user install requested' }
            if ($File -like '*tesseract*.exe' -and $Options -contains '/CurrentUser' -and
                $Options -contains '/LANGUAGES=rus' -and $Options[-1] -eq "/D=$scratch\Programs\Tesseract-OCR") {
                throw 'Tesseract user install requested'
            }
            throw 'Unexpected installer arguments'
        }
        Expect-Error { Get-IngestPython $scratch } 'Python user install requested'
        Expect-Error { Install-IngestOcr $scratch $scratch 'unused' } 'Tesseract user install requested'
    }
    Write-Output 'IngestDependencies.Tests: PASS'
}
finally {
    $env:LOCALAPPDATA = $oldLocal
    $env:ProgramFiles = $oldPrograms
    $base = [IO.Path]::GetFullPath((Join-Path $Root 'dist\test-scratch'))
    $resolved = [IO.Path]::GetFullPath($scratch)
    if ($resolved.StartsWith($base + '\', [StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $resolved)) {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
