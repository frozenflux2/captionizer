# Builds the standalone app into dist\Captionizer. Run setup.ps1 first.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = "$root\.venv\Scripts\python.exe"
$model = 'models\large-v3-turbo'
if (-not (Test-Path $python) -or -not (Test-Path "$root\$model\model.bin")) { throw 'Run setup.ps1 first.' }

& $python -m pip install --disable-pip-version-check --quiet -r "$root\packaging\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw 'Installing PyInstaller failed.' }

New-Item -ItemType Directory -Force "$root\build" | Out-Null
& $python "$root\packaging\make_icon.py" "$root\build\captionizer.ico"
if ($LASTEXITCODE -ne 0) { throw 'Creating the icon failed.' }

& $python -m PyInstaller "$root\packaging\captionizer.spec" --noconfirm --log-level WARN `
    --distpath "$root\dist" --workpath "$root\build"
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }

New-Item -ItemType Directory -Force "$root\dist\Captionizer\$model" | Out-Null
Copy-Item "$root\$model\*" "$root\dist\Captionizer\$model"
Write-Host "Built $root\dist\Captionizer\Captionizer.exe"
