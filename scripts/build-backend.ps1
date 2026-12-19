$ErrorActionPreference = 'Stop'

# Shared PyInstaller hidden-import list, one module per line (see pyinstaller-hidden-imports.txt).
# Read and validated up front so an unusable list fails before dependency
# installation or removal of the previous packaged binary.
$hiddenImportsFile = Join-Path $PSScriptRoot 'pyinstaller-hidden-imports.txt'
if (!(Test-Path -LiteralPath $hiddenImportsFile -PathType Leaf)) {
  throw "PyInstaller hidden imports list not found: $hiddenImportsFile"
}
$hiddenImports = @(Get-Content -LiteralPath $hiddenImportsFile | Where-Object { $_ -and -not $_.StartsWith('#') })
if ($hiddenImports.Count -eq 0) {
  throw "PyInstaller hidden imports list is empty: $hiddenImportsFile"
}
$hiddenImportArgs = $hiddenImports | ForEach-Object { "--hidden-import=$_" }

Write-Host 'Building React UI (static assets)...'
Push-Location 'apps\dsa-web'
if (!(Test-Path 'node_modules')) {
  npm install
}
npm run build
Pop-Location

$pythonBin = $env:PYTHON_BIN
if ([string]::IsNullOrWhiteSpace($pythonBin)) {
  $pythonBin = 'python'
}

Write-Host "Using Python: $pythonBin"

Write-Host 'Verifying static asset references (source)...'
& $pythonBin "${PSScriptRoot}\check_static_assets.py" 'static'
if ($LASTEXITCODE -ne 0) {
  throw "Static asset sanity check failed for source static/. See GitHub #1064."
}

function Test-PythonCode {
  param(
    [string]$Python,
    [string]$Code
  )

  try {
    & $Python -c $Code *> $null
    return ($LASTEXITCODE -eq 0)
  } catch {
    return $false
  }
}

Write-Host 'Building backend executable...'
if (-not (Test-PythonCode -Python $pythonBin -Code "import PyInstaller")) {
  & $pythonBin -m pip install pyinstaller
}

Write-Host 'Installing backend dependencies...'
& $pythonBin -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) {
  throw "pip install -r requirements.txt failed with exit code $LASTEXITCODE."
}

Write-Host 'Checking python-multipart availability...'
if (-not (Test-PythonCode -Python $pythonBin -Code "import multipart, multipart.multipart")) {
  throw 'python-multipart is not importable in the selected Python environment.'
}

Write-Host 'Checking built-in screening availability...'
if (-not (Test-PythonCode -Python $pythonBin -Code "import src.services.screening.service")) {
  throw 'src.services.screening.service is not importable after installing requirements.'
}

if (Test-Path 'dist\backend') {
  Remove-Item -Recurse -Force 'dist\backend'
}
New-Item -ItemType Directory -Path 'dist\backend' | Out-Null

if (Test-Path 'dist\stock_analysis') {
  Remove-Item -Recurse -Force 'dist\stock_analysis'
}

if (Test-Path 'build\stock_analysis') {
  Remove-Item -Recurse -Force 'build\stock_analysis'
}

$pyInstallerArgs = @(
  '-m', 'PyInstaller',
  '--name', 'stock_analysis',
  '--onedir',
  '--noconfirm',
  '--noconsole',
  '--add-data', 'static;static',
  '--add-data', 'strategies;strategies',
  '--add-data', 'templates;templates',
  '--collect-data', 'tiktoken',
  '--collect-all', 'src.services.screening'
)
$pyInstallerArgs += $hiddenImportArgs
$pyInstallerArgs += 'main.py'

Write-Host "Running: $pythonBin $($pyInstallerArgs -join ' ')"
& $pythonBin @pyInstallerArgs
if ($LASTEXITCODE -ne 0) {
  throw "PyInstaller failed with exit code $LASTEXITCODE."
}

if (!(Test-Path 'dist\stock_analysis')) {
  throw 'PyInstaller finished but dist\stock_analysis was not generated.'
}

Copy-Item -Path 'dist\stock_analysis' -Destination 'dist\backend\stock_analysis' -Recurse -Force

Write-Host 'Verifying packaged built-in screening importability...'
$packagedEntry = Join-Path 'dist\backend\stock_analysis' 'stock_analysis.exe'
if (-not (Test-Path $packagedEntry)) {
  throw "Packaged backend entrypoint not found: $packagedEntry"
}
$previousProbe = $env:DSA_PACKAGED_ALPHASIFT_IMPORT_PROBE
try {
  $env:DSA_PACKAGED_ALPHASIFT_IMPORT_PROBE = '1'
  $probeProcess = Start-Process -FilePath $packagedEntry -Wait -PassThru
  if ($probeProcess.ExitCode -ne 0) {
    throw "Packaged backend cannot import src.services.screening.service; probe exited with code $($probeProcess.ExitCode)."
  }
} finally {
  if ($null -eq $previousProbe) {
    Remove-Item Env:DSA_PACKAGED_ALPHASIFT_IMPORT_PROBE -ErrorAction SilentlyContinue
  } else {
    $env:DSA_PACKAGED_ALPHASIFT_IMPORT_PROBE = $previousProbe
  }
}

Write-Host 'Verifying static asset references (packaged)...'
$packagedStatic = Join-Path 'dist\backend\stock_analysis' '_internal\static'
if (-not (Test-Path $packagedStatic)) {
  $packagedStatic = Join-Path 'dist\backend\stock_analysis' 'static'
}
if (Test-Path $packagedStatic) {
  & $pythonBin "${PSScriptRoot}\check_static_assets.py" $packagedStatic
  if ($LASTEXITCODE -ne 0) {
    throw "Static asset sanity check failed for packaged $packagedStatic. See GitHub #1064."
  }
} else {
  Write-Warning "Could not locate packaged static directory under dist\backend\stock_analysis; skipping post-package check."
}

Write-Host 'Verifying packaged built-in strategies...'
$sourceStrategyCount = @(Get-ChildItem -Path 'strategies' -Filter '*.yaml' -File).Count
$packagedStrategies = Join-Path 'dist\backend\stock_analysis' '_internal\strategies'
if (-not (Test-Path $packagedStrategies)) {
  $packagedStrategies = Join-Path 'dist\backend\stock_analysis' 'strategies'
}
if (-not (Test-Path $packagedStrategies)) {
  throw 'Packaged strategies directory not found under dist\backend\stock_analysis.'
}
$packagedStrategyCount = @(Get-ChildItem -Path $packagedStrategies -Filter '*.yaml' -File).Count
if ($packagedStrategyCount -ne $sourceStrategyCount) {
  throw "Packaged strategies count mismatch: expected $sourceStrategyCount, got $packagedStrategyCount."
}

Write-Host 'Verifying packaged report templates...'
$sourceTemplateCount = @(Get-ChildItem -Path 'templates' -Filter '*.j2' -File).Count
$packagedTemplates = Join-Path 'dist\backend\stock_analysis' '_internal\templates'
if (-not (Test-Path $packagedTemplates)) {
  $packagedTemplates = Join-Path 'dist\backend\stock_analysis' 'templates'
}
if (-not (Test-Path $packagedTemplates)) {
  throw 'Packaged templates directory not found under dist\backend\stock_analysis.'
}
$packagedTemplateCount = @(Get-ChildItem -Path $packagedTemplates -Filter '*.j2' -File).Count
if ($packagedTemplateCount -ne $sourceTemplateCount) {
  throw "Packaged templates count mismatch: expected $sourceTemplateCount, got $packagedTemplateCount."
}

Write-Host 'Backend build completed.'

Write-Host 'Building desktop DB guard helper (onefile, stdlib only)...'
$guardPyInstallerArgs = @(
  '-m', 'PyInstaller',
  '--name', 'desktop_db_guard',
  '--onefile',
  '--noconfirm',
  '--console',
  "${PSScriptRoot}\desktop_db_guard_entry.py"
)
Write-Host "Running: $pythonBin $($guardPyInstallerArgs -join ' ')"
& $pythonBin @guardPyInstallerArgs
if ($LASTEXITCODE -ne 0) {
  throw "PyInstaller desktop_db_guard helper failed with exit code $LASTEXITCODE."
}
if (!(Test-Path 'dist\desktop_db_guard.exe')) {
  throw 'desktop_db_guard.exe was not generated.'
}
