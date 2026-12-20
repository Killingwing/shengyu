param([string]$Python = 'python')

$ErrorActionPreference = 'Stop'
$Python = (Get-Command $Python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source

Push-Location -LiteralPath $PSScriptRoot
try {
    $output = Join-Path $PSScriptRoot 'build-windows'
    $html = Join-Path $PSScriptRoot 'studio.html'
    $models = Join-Path $PSScriptRoot 'voice_models.json'
    $entry = Join-Path $PSScriptRoot 'studio.py'
    & $Python -m PyInstaller --noconfirm --onedir --windowed --name Shengyu `
        --icon (Join-Path $PSScriptRoot 'studio.ico') --add-data "${html}:." --add-data "${models}:." `
        --distpath (Join-Path $output 'app') --workpath (Join-Path $output 'work') `
        --specpath $output --log-level WARN $entry
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

    $bundle = Join-Path $output 'app\Shengyu'
    $program = Join-Path $bundle 'Shengyu.exe'
    $check = Start-Process -FilePath $program -ArgumentList '--check-installation' -WindowStyle Hidden -Wait -PassThru
    if ($check.ExitCode -ne 0) { throw 'The bundled application failed its startup check.' }

    Copy-Item -LiteralPath README.md, LICENSE -Destination $bundle
    @'
from importlib.metadata import distributions
from pathlib import Path
from shutil import copy2
import sys

notices = Path(sys.argv[1])
notices.mkdir(exist_ok=True)
copy2(Path(sys.base_prefix) / "LICENSE.txt", notices / "Python-LICENSE.txt")
for package in distributions():
    for file in package.files or ():
        if ".." in file.parts or not file.name.lower().startswith(("license", "copying", "notice")):
            continue
        source = file.locate()
        if source.is_file():
            target = notices / package.metadata["Name"] / file
            target.parent.mkdir(parents=True, exist_ok=True)
            copy2(source, target)
'@ | & $Python - (Join-Path $bundle 'third-party-notices')
    if ($LASTEXITCODE -ne 0) { throw 'The bundled third-party notices could not be collected.' }
    $archive = Join-Path $output 'shengyu-windows-x64.zip'
    Compress-Archive -Path $bundle -DestinationPath $archive -Force
    $digest = (Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash.ToLowerInvariant()
    "$digest  shengyu-windows-x64.zip" | Set-Content -LiteralPath "$archive.sha256" -Encoding ascii
    Write-Output $archive
} finally {
    Pop-Location
}
