param(
    [string]$FrontendPath = (Join-Path (Split-Path -Parent $PSScriptRoot) 'frontend'),
    [string]$PythonPath = (Join-Path (Split-Path -Parent $PSScriptRoot) '.venv\Scripts\python.exe'),
    [switch]$SkipFrontendBuild,
    [switch]$SkipInstaller
)
$ErrorActionPreference = 'Stop'
$projectPath = Split-Path -Parent $PSScriptRoot
$previousLocation = Get-Location
$previousPythonPath = $env:PYTHONPATH
try {
    $releaseRoot = Join-Path $projectPath 'dist\windows\VisionWarden'
    $runningRelease = Get-Process -Name VisionWarden,VisionWardenProbe -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($releaseRoot + '\', [System.StringComparison]::OrdinalIgnoreCase) }
    if ($runningRelease) { throw 'Cerrá la copia de validación de VisionWarden antes de reconstruirla' }
    if (-not $SkipFrontendBuild) {
        Set-Location -LiteralPath $FrontendPath
        & npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw 'Falló la compilación de React' }
    }
    Set-Location -LiteralPath $projectPath
    $toolPackages = Join-Path $PSScriptRoot '.tools\python'
    $backendPackages = Join-Path $projectPath '.venv\Lib\site-packages'
    $env:PYTHONPATH = "$toolPackages;$backendPackages"
    & $PythonPath -B packaging\release_helpers.py --frontend (Join-Path $FrontendPath 'dist')
    if ($LASTEXITCODE -ne 0) { throw 'Falló la preparación de entradas permitidas' }
    $specPath = Join-Path $PSScriptRoot 'VisionWarden.spec'
    $distPath = Join-Path $projectPath 'dist\windows'
    $workPath = Join-Path $PSScriptRoot '.build\pyinstaller'
    Set-Location -LiteralPath (Join-Path $PSScriptRoot '.build\stage')
    & $PythonPath -m PyInstaller --noconfirm --distpath $distPath --workpath $workPath $specPath
    if ($LASTEXITCODE -ne 0) { throw 'Falló el ejecutable' }
    Set-Location -LiteralPath $projectPath
    & $PythonPath -B packaging\release_helpers.py --audit dist\windows\VisionWarden
    if ($LASTEXITCODE -ne 0) { throw 'Falló la auditoría de archivos' }
    if (-not $SkipInstaller) {
        & (Join-Path $PSScriptRoot '.tools\inno\ISCC.exe') packaging\VisionWarden.iss
        if ($LASTEXITCODE -ne 0) { throw 'Falló el instalador' }
    }
    Write-Output 'Compilación completada. Auditoría disponible en dist\windows\release-audit.json.'
} finally {
    $env:PYTHONPATH = $previousPythonPath
    Set-Location -LiteralPath $previousLocation.Path
}
