# Installs everything Captionizer needs. Safe to run again.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot

function Find-Python {
    'C:\Python312\python.exe', "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" |
        Where-Object { Test-Path $_ } | Select-Object -First 1
}

$packages = @()
if (-not (Find-Python)) { $packages += 'python312' }
# The Whisper engine needs the Visual C++ runtime, which Windows does not include.
if (-not (Test-Path "$env:SystemRoot\System32\msvcp140.dll")) { $packages += 'vcredist140' }
if ($packages) {
    $choco = "$env:ProgramData\chocolatey\bin\choco.exe"
    if (-not (Test-Path $choco)) { throw 'Install Chocolatey first: https://chocolatey.org/install' }
    # Chocolatey needs administrator rights, so Windows asks for permission here.
    Start-Process $choco "install $($packages -join ' ') -y" -Verb RunAs -Wait
}
$python = Find-Python
if (-not $python) { throw 'Python 3.12 was not installed.' }

if (-not (Test-Path "$root\.venv\Scripts\python.exe")) { & $python -m venv "$root\.venv" }
& "$root\.venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r "$root\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw 'Installing the Python libraries failed.' }

$model = "$root\models\large-v3-turbo"
$source = 'https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/main'
New-Item -ItemType Directory -Force $model | Out-Null
foreach ($file in 'config.json', 'preprocessor_config.json', 'tokenizer.json', 'vocabulary.json', 'model.bin') {
    if (Test-Path "$model\$file") { continue }
    # Download under a temporary name so an interrupted file is never mistaken for a complete one.
    curl.exe -L --fail --retry 3 -o "$model\$file.part" "$source/$file"
    if ($LASTEXITCODE -ne 0) { throw "Downloading $file failed." }
    Move-Item "$model\$file.part" "$model\$file"
}
Write-Host 'Ready. Start the app with Captionizer.bat'
