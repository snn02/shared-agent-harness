# Loaded by install.ps1 only after package verification and explicit opt-in.
function Get-VerifiedDownload([string]$Uri, [string]$File, [string]$Sha256) {
    $ProgressPreference = 'SilentlyContinue'
    Write-Host "Download: $Uri"
    Invoke-WebRequest -UseBasicParsing -Uri $Uri -OutFile $File -TimeoutSec 180
    if ((Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash -ne $Sha256) {
        throw "SHA-256 mismatch: $Uri"
    }
}

function Invoke-DependencyInstaller([string]$File, [string[]]$Options) {
    $process = Start-Process -FilePath $File -ArgumentList $Options -WorkingDirectory (Split-Path -Parent $File) -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Installer exit code $($process.ExitCode): $File" }
}

function Test-IngestPython([string]$Exe) {
    if (-not (Test-Path -LiteralPath $Exe -PathType Leaf) -or $Exe -like '*\Microsoft\WindowsApps\*') { return $false }
    try {
        & $Exe -I -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3,12) and sys.maxsize > 2**32 else 1)' 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
}

function Get-IngestPython([string]$Stage) {
    $default = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
    $paths = @($default, (Join-Path $env:ProgramFiles 'Python312\python.exe'))
    foreach ($key in 'HKCU:\Software\Python\PythonCore\3.12\InstallPath', 'HKLM:\Software\Python\PythonCore\3.12\InstallPath') {
        if (Test-Path -LiteralPath $key) {
            $paths += (Get-ItemProperty -LiteralPath $key).ExecutablePath
        }
    }
    $paths += @(Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue | ForEach-Object { $_.Source })
    foreach ($candidate in $paths) {
        if ($candidate -and (Test-IngestPython $candidate)) { return $candidate }
    }
    if (Test-Path -LiteralPath (Split-Path -Parent $default)) {
        throw "Existing Python312 folder is unusable. Repair Python 3.12 x64 first: $default"
    }
    $file = Join-Path $Stage 'python-3.12.10-amd64.exe'
    Get-VerifiedDownload 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' $file '67b5635e80ea51072b87941312d00ec8927c4db9ba18938f7ad2d27b328b95fb'
    Invoke-DependencyInstaller $file @('/quiet','InstallAllUsers=0','PrependPath=0','Include_launcher=0','Include_pip=1','Include_test=0','AssociateFiles=0','Shortcuts=0')
    if (-not (Test-IngestPython $default)) { throw "Python installation could not be verified at $default" }
    return $default
}

function Install-IngestRuntime([string]$Profile, [string]$Skill, [string]$Stage) {
    $venv = Join-Path $env:LOCALAPPDATA 'document-ingest\runtime\.venv'
    $python = Join-Path $venv 'Scripts\python.exe'
    Assert-SafeTarget $Profile $python $true
    if (-not (Test-Path -LiteralPath $python)) {
        if ((Test-Path -LiteralPath $venv) -and (Get-ChildItem -LiteralPath $venv -Force | Select-Object -First 1)) {
            throw "Incomplete Python environment. Check $venv before retrying."
        }
        $base = Get-IngestPython $Stage
        & $base -I -m venv $venv | Out-Host
        if ($LASTEXITCODE -ne 0) { throw "Could not create $venv" }
    }
    Assert-SafeTarget $Profile $python $true
    if (-not (Test-IngestPython $python)) { throw "Expected Python 3.12 x64 in $venv" }
    & $python -I -c 'import sys, pathlib; sys.exit(sys.prefix == sys.base_prefix or pathlib.Path(sys.prefix) != pathlib.Path(sys.argv[1]))' $venv
    if ($LASTEXITCODE -ne 0) { throw 'Refusing to install packages outside the dedicated virtual environment' }
    $requirements = Join-Path $Skill 'scripts\requirements.txt'
    Assert-SafeTarget $Profile $requirements $true
    if ((Get-FileHash -LiteralPath $requirements -Algorithm SHA256).Hash -ne '92623af92d4e79a5daef6ed3e6d6735f930c09a2e7b9ab7aac57e8a7c787bba9') {
        throw 'Unexpected requirements.txt for document-ingest v0.1.0'
    }
    & $python -I -m pip --isolated --disable-pip-version-check install --only-binary=:all: --quiet --requirement $requirements | Out-Host
    if ($LASTEXITCODE -ne 0) {
        if ($venv.Length -gt 125) {
            Write-Warning "Long environment path ($($venv.Length) characters). For WinError 206 or Errno 2, check Windows long path support: https://pip.pypa.io/warnings/enable-long-paths"
        }
        throw "Python package installation failed in $venv. Review the pip message above."
    }
    & $python -I -m pip --isolated --disable-pip-version-check check | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'Python package dependency check failed' }
    & $python -I -c 'import docx, pdfplumber, pypdfium2, PIL, defusedxml, lxml, mobi'
    if ($LASTEXITCODE -ne 0) { throw 'Python import check failed' }
    Write-Host "Ingest Python: $python"
    return $python
}

function Add-IngestOcrPath([string]$Directory) {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
    try {
        $raw = [string]$key.GetValue('Path', '', 'DoNotExpandEnvironmentNames')
        $paths = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::ExpandEnvironmentVariables($raw)
        if (($paths.Split(';') | ForEach-Object { $_.TrimEnd('\') }) -notcontains $Directory) {
            $kind = if ($key.GetValueNames() -contains 'Path') { $key.GetValueKind('Path') } else { 'ExpandString' }
            $new = if ($raw -and -not $raw.EndsWith(';')) { $raw + ';' + $Directory } else { $raw + $Directory }
            if ($key.GetValue('Path', '', 'DoNotExpandEnvironmentNames') -cne $raw) { throw 'User PATH changed. Retry installation.' }
            $key.SetValue('Path', $new, $kind)
            Write-Host "Added to user PATH: $Directory. Restart applications to pick up the change."
            if (-not ('Harness.EnvironmentNotify' -as [type])) {
                Add-Type -Namespace Harness -Name EnvironmentNotify -MemberDefinition '[System.Runtime.InteropServices.DllImport("user32.dll",CharSet=System.Runtime.InteropServices.CharSet.Unicode)] public static extern System.IntPtr SendMessageTimeout(System.IntPtr hWnd, uint Msg, System.UIntPtr wParam, string lParam, uint flags, uint timeout, out System.UIntPtr result);'
            }
            $result = [UIntPtr]::Zero
            [void][Harness.EnvironmentNotify]::SendMessageTimeout([IntPtr]0xffff, 0x1a, [UIntPtr]::Zero, 'Environment', 2, 1000, [ref]$result)
        }
    }
    finally { $key.Close() }
    if (($env:Path -split ';') -notcontains $Directory) { $env:Path += ';' + $Directory }
}

function Install-IngestOcr([string]$Profile, [string]$Stage, [string]$Python) {
    $userDir = Join-Path $env:LOCALAPPDATA 'Programs\Tesseract-OCR'
    $systemDir = Join-Path $env:ProgramFiles 'Tesseract-OCR'
    $fresh = $false
    $found = Get-Command tesseract.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $exe = if ($found) { $found.Source } else { Join-Path $userDir 'tesseract.exe' }
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
        $systemExe = Join-Path $systemDir 'tesseract.exe'
        if (Test-Path -LiteralPath $systemExe -PathType Leaf) { $exe = $systemExe }
        else {
            Assert-SafeTarget $Profile $userDir $false
            if ((Test-Path -LiteralPath $userDir) -or (Test-Path -LiteralPath 'HKCU:\Software\Tesseract-OCR')) {
                throw 'An existing Tesseract installation needs repair. Add tesseract.exe to PATH and retry.'
            }
            $file = Join-Path $Stage 'tesseract-ocr-w64-setup-5.5.6.20261219.exe'
            Get-VerifiedDownload "https://github.com/tesseract-ocr/tesseract/releases/download/5.5.6/$(Split-Path -Leaf $file)" $file '094084a2c183be3b2d834ae5e15a942ebb85695ea164b1364e50d650c931d7e8'
            # NSIS requires /D to be the last argument, unquoted even with spaces.
            Invoke-DependencyInstaller $file @('/S','/CurrentUser','/LANGUAGES=rus',"/D=$userDir")
            $fresh = $true
        }
    }
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw "Tesseract missing: $exe" }
    $dir = Split-Path -Parent $exe
    $available = @(& $exe --list-langs)
    if ($LASTEXITCODE -ne 0) { throw "Cannot list Tesseract languages at $exe" }
    $hashes = @{
        rus = 'e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225'
        eng = '7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2'
    }
    $data = if ($env:TESSDATA_PREFIX) { $env:TESSDATA_PREFIX } else { Join-Path $dir 'tessdata' }
    foreach ($lang in 'rus','eng') {
        $dest = Join-Path $data "$lang.traineddata"
        if ($available -contains $lang) {
            if ($fresh -and -not $env:TESSDATA_PREFIX -and (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash -ne $hashes[$lang]) {
                throw "Unexpected SHA-256 for the downloaded $lang model. Check the official tessdata_fast release."
            }
            continue
        }
        if (Test-Path -LiteralPath $dest) { throw "Tesseract cannot load $dest. Check TESSDATA_PREFIX." }
        $file = Join-Path $Stage "$lang.traineddata"
        Get-VerifiedDownload "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/87416418657359cb625c412a48b6e1d6d41c29bd/$lang.traineddata" $file $hashes[$lang]
        try {
            if ($dir -eq $userDir -and -not $env:TESSDATA_PREFIX) { Ensure-OrdinaryDirectory $Profile $data }
            [IO.File]::Copy($file, $dest, $false)
        } catch { throw "Cannot add $lang to $data. Install the missing model in the active tessdata directory and retry. $($_.Exception.Message)" }
    }
    if (-not $found) { Add-IngestOcrPath $dir }
    # Exercise the same lookup, language list and stdin pipeline used by extract_pdf.py.
    $probe = @'
import io, shutil, subprocess
from PIL import Image, ImageDraw
exe = shutil.which('tesseract')
if not exe:
    raise SystemExit('Tesseract not found in PATH')
langs = subprocess.run([exe, '--list-langs'], capture_output=True, text=True, check=True)
if not {'rus','eng'}.issubset((langs.stdout + '\n' + langs.stderr).splitlines()):
    raise SystemExit('Tesseract needs rus and eng')
image = Image.new('RGB', (480,120), 'white')
ImageDraw.Draw(image).text((20,30), 'Hello 123', fill='black', font_size=44)
data = io.BytesIO()
image.save(data, format='PNG')
scan = subprocess.run([exe,'stdin','stdout','-l','rus+eng'], input=data.getvalue(), capture_output=True, timeout=30)
if scan.returncode or b'123' not in scan.stdout or b'Failed loading language' in scan.stderr:
    raise SystemExit('OCR check failed: ' + scan.stderr.decode('utf-8','replace'))
print('Tesseract rus+eng: OK')
'@
    $probe | & $Python -I -
    if ($LASTEXITCODE -ne 0) { throw 'OCR verification failed' }
}

function Install-IngestDependencies([string]$Profile, [string]$Skill) {
    if ([IO.Path]::GetFullPath($Profile).TrimEnd('\') -ne [IO.Path]::GetFullPath($env:USERPROFILE).TrimEnd('\')) {
        throw 'Dependency setup is only available for the current Windows user.'
    }
    if (-not [Environment]::Is64BitOperatingSystem) { throw 'Dependency setup requires 64-bit Windows' }
    $stage = Join-Path $env:LOCALAPPDATA ('document-ingest\setup-' + [guid]::NewGuid().ToString('N'))
    Assert-SafeTarget $Profile $stage $false
    New-Item -ItemType Directory -Path $stage | Out-Null
    try {
        $python = Install-IngestRuntime $Profile $Skill $stage
        Install-IngestOcr $Profile $stage $python
        Write-Output 'document-ingest dependencies: ready'
    }
    finally {
        Assert-SafeTarget $Profile $stage $false
        if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
    }
}
