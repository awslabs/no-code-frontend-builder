# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# No-Code Frontend Builder Windows Build Script
# Run this from PowerShell on Windows

$ErrorActionPreference = "Stop"

Write-Host "🚀 Building No-Code Frontend Builder Electron App for Windows" -ForegroundColor Cyan
Write-Host "=============================================" -ForegroundColor Cyan

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $ScriptDir
$ParserDir = Join-Path $RootDir "backend\trusted_parser"

Set-Location $ScriptDir

# Load the packaging manifest shared with build.sh. It is the single source
# of truth for the packaged directory list and the bundled runtime
# versions/URLs/checksums. The checksum verification is a supply-chain
# control, so an absent or malformed manifest is a hard failure.
$ManifestPath = Join-Path $ScriptDir "packaging-manifest.json"
if (-not (Test-Path $ManifestPath)) {
    throw "packaging-manifest.json not found at $ManifestPath"
}
try {
    $Manifest = Get-Content -Raw -Path $ManifestPath | ConvertFrom-Json
} catch {
    throw "packaging-manifest.json is malformed: $($_.Exception.Message)"
}
$PackagedDirs = @($Manifest.copied_dirs)
$BackendExcludeGlobs = @($Manifest.backend_exclude_globs)
$LegalFiles = @($Manifest.legal_files)
$PythonRuntime = $Manifest.runtimes.python.platforms.'win-x64'
$NodeRuntime = $Manifest.runtimes.node.platforms.'win-x64'
$NodeVersion = $Manifest.runtimes.node.version
if ($PackagedDirs.Count -eq 0 -or $LegalFiles.Count -eq 0 -or
    -not $PythonRuntime.url -or -not $PythonRuntime.sha256 -or
    -not $NodeRuntime.url -or -not $NodeRuntime.sha256 -or
    -not $NodeVersion) {
    throw "packaging-manifest.json is missing required packaging values."
}

# Detect architecture
$Arch = if ([Environment]::Is64BitOperatingSystem) { "x64" } else { "x86" }
Write-Host "Building for architecture: $Arch"

# Step 1: Install Electron dependencies
Write-Host ""
Write-Host "📦 Installing Electron dependencies..." -ForegroundColor Yellow
npm ci

# Build the application-owned parser before resource staging.
Write-Host ""
Write-Host "Building trusted source parser..." -ForegroundColor Yellow
npm ci --prefix "$ParserDir" --ignore-scripts
if ($LASTEXITCODE -ne 0) { throw "Trusted parser dependency installation failed." }
npm run build --prefix "$ParserDir"
if ($LASTEXITCODE -ne 0) { throw "Trusted parser build failed." }

# Step 2: Build the React frontend
Write-Host ""
Write-Host "⚛️  Building React frontend..." -ForegroundColor Yellow
Set-Location "$RootDir\web-app"
npm ci
npm run build

# Step 3: Copy built frontend to electron folder
Write-Host ""
Write-Host "📁 Copying frontend build..." -ForegroundColor Yellow
if (Test-Path "$ScriptDir\web-app") {
    Remove-Item -Recurse -Force "$ScriptDir\web-app"
}
New-Item -ItemType Directory -Path "$ScriptDir\web-app" -Force | Out-Null
Copy-Item -Recurse "$RootDir\web-app\dist\*" "$ScriptDir\web-app\"

# Step 4: Copy backend
Write-Host ""
Write-Host "🐍 Copying backend..." -ForegroundColor Yellow
if (Test-Path "$ScriptDir\backend") {
    Remove-Item -Recurse -Force "$ScriptDir\backend"
}
New-Item -ItemType Directory -Path "$ScriptDir\backend" -Force | Out-Null
Copy-Item "$RootDir\backend\*.py" "$ScriptDir\backend\"
New-Item -ItemType Directory -Path "$ScriptDir\backend\code_validator" -Force | Out-Null
Copy-Item "$RootDir\backend\code_validator\*.py" "$ScriptDir\backend\code_validator\"
# The test suite is not shipped: pytest is not bundled, so these files could
# never run from the package. Prune after copying rather than filtering each
# glob, so the walk covers subpackages too and a new exclusion only has to be
# added to the manifest.
foreach ($excludeGlob in $BackendExcludeGlobs) {
    Get-ChildItem -Path "$ScriptDir\backend" -Recurse -File -Filter $excludeGlob | Remove-Item -Force
}
Copy-Item "$RootDir\backend\requirements.in" "$ScriptDir\backend\"
Copy-Item "$RootDir\backend\requirements.txt" "$ScriptDir\backend\"
New-Item -ItemType Directory -Path "$ScriptDir\backend\trusted_parser\dist" -Force | Out-Null
Copy-Item "$ParserDir\dist\runner.cjs", "$ParserDir\dist\babel-parser.cjs", "$ParserDir\dist\babel-parser.LICENSE" "$ScriptDir\backend\trusted_parser\dist\"

# Step 5: Copy template and prompts
Write-Host ""
Write-Host "📋 Copying template, prompts, and starters..." -ForegroundColor Yellow
@($PackagedDirs) | ForEach-Object {
    if (Test-Path "$ScriptDir\$_") {
        Remove-Item -Recurse -Force "$ScriptDir\$_"
    }
    Copy-Item -Recurse "$RootDir\$_" "$ScriptDir\"
}

Write-Host "📄 Copying license notices..." -ForegroundColor Yellow
if (Test-Path "$ScriptDir\legal") {
    Remove-Item -Recurse -Force "$ScriptDir\legal"
}
New-Item -ItemType Directory -Path "$ScriptDir\legal" -Force | Out-Null
@($LegalFiles) | ForEach-Object {
    Copy-Item (Join-Path $RootDir $_) "$ScriptDir\legal\"
}

# Remove node_modules from template
Get-ChildItem -Path "$ScriptDir\template" -Recurse -Directory -Filter "node_modules" | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
# Likewise for dist/: `npm run build` in the template leaves its gitignored
# build output behind, and Copy-Item copies it. Generated projects never use it.
Get-ChildItem -Path "$ScriptDir\template" -Recurse -Directory -Filter "dist" | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# Step 6: Download standalone Python for Windows
Write-Host ""
Write-Host "🐍 Setting up standalone Python..." -ForegroundColor Yellow
$PythonDir = "$ScriptDir\python-standalone"
if (Test-Path $PythonDir) {
    Remove-Item -Recurse -Force $PythonDir
}
New-Item -ItemType Directory -Path $PythonDir -Force | Out-Null

$PythonUrl = $PythonRuntime.url
$PythonSha256 = $PythonRuntime.sha256
$PythonArchive = "$env:TEMP\python-standalone.tar.gz"

function Assert-Sha256 {
    param(
        [string]$Path,
        [string]$Expected
    )

    $Actual = (Get-FileHash -Algorithm SHA256 -Path $Path).Hash.ToLowerInvariant()
    if ($Actual -ne $Expected) {
        throw "SHA-256 mismatch for $Path. Expected $Expected, got $Actual."
    }
}

Write-Host "   Downloading Python..."
Invoke-WebRequest -Uri $PythonUrl -OutFile $PythonArchive
Assert-Sha256 -Path $PythonArchive -Expected $PythonSha256

Write-Host "   Extracting Python..."
tar -xzf $PythonArchive -C $PythonDir --strip-components=1
Remove-Item $PythonArchive

Write-Host "   Installing Python dependencies..."
& "$PythonDir\python.exe" -m pip install --isolated --index-url https://pypi.org/simple --require-hashes --no-deps --target="$PythonDir\Lib\site-packages" -r "$RootDir\backend\requirements.txt" --quiet

# Step 7: Download standalone Node.js for Windows
Write-Host ""
Write-Host "📦 Setting up standalone Node.js..." -ForegroundColor Yellow
$NodeDir = "$ScriptDir\node-standalone"
if (Test-Path $NodeDir) {
    Remove-Item -Recurse -Force $NodeDir
}
New-Item -ItemType Directory -Path $NodeDir -Force | Out-Null

$NodeUrl = $NodeRuntime.url
$NodeSha256 = $NodeRuntime.sha256
$NodeArchive = "$env:TEMP\node-standalone.zip"

Write-Host "   Downloading Node.js..."
Invoke-WebRequest -Uri $NodeUrl -OutFile $NodeArchive
Assert-Sha256 -Path $NodeArchive -Expected $NodeSha256

Write-Host "   Extracting Node.js..."
Expand-Archive -Path $NodeArchive -DestinationPath "$env:TEMP\node-extract" -Force
Move-Item "$env:TEMP\node-extract\node-v$($NodeVersion)-win-x64\*" $NodeDir
Remove-Item -Recurse -Force "$env:TEMP\node-extract"
Remove-Item $NodeArchive

# Step 8: Build the Electron app
Write-Host ""
Write-Host "🔨 Building Electron app..." -ForegroundColor Yellow
Set-Location $ScriptDir
npm run build:win

Write-Host ""
Write-Host "✅ Build complete!" -ForegroundColor Green
Write-Host ""
Write-Host "📍 Output: $ScriptDir\dist\" -ForegroundColor Cyan
Write-Host ""
Write-Host "📋 User requirements:" -ForegroundColor Yellow
Write-Host "   • Windows Subsystem for Linux (WSL) must be installed"
Write-Host "   • kiro-cli must be installed inside WSL"
Write-Host ""

Get-ChildItem "$ScriptDir\dist\*.exe" | ForEach-Object {
    Write-Host "   $($_.Name) - $([math]::Round($_.Length / 1MB, 2)) MB"
}
