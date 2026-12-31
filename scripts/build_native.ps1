# Build native kproc shared libraries from pure KiranaLang source (`src/kproc.krn`).
# KiranaLang's `build --shared` automatically compiles with `-OReleaseFast -mcpu=baseline`
# and exports `kirana_free_str` and `kirana_proc_last_status`.
param(
    [string]$KiranaExe = "kirana",
    [switch]$AllTargets
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Src = Join-Path $Root "src\kproc.krn"
$OutDir = Join-Path $Root "python\src\kproc\bin"
New-Item -ItemType Directory -Force $OutDir | Out-Null

Write-Host "Building native Windows x86_64 kproc.dll..." -ForegroundColor Cyan
$WinDll = Join-Path $OutDir "kproc.dll"
& $KiranaExe build --shared $Src --target x86_64-windows-gnu -o $WinDll
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Remove-Item -Force -ErrorAction SilentlyContinue `
    (Join-Path $OutDir "kproc.lib"), `
    (Join-Path $OutDir "kproc.aot.lib"), `
    (Join-Path $OutDir "kproc.pdb"), `
    (Join-Path $OutDir "kproc.exp")

if ($AllTargets) {
    Write-Host "Cross-compiling Linux x86_64 libkproc-linux-x86_64.so..." -ForegroundColor Cyan
    & $KiranaExe build --shared $Src --target x86_64-linux-gnu -o (Join-Path $OutDir "libkproc-linux-x86_64.so")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "Cross-compiling Linux ARM64 libkproc-linux-aarch64.so..." -ForegroundColor Cyan
    & $KiranaExe build --shared $Src --target aarch64-linux-gnu -o (Join-Path $OutDir "libkproc-linux-aarch64.so")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host "Native kproc libraries built in $OutDir" -ForegroundColor Green
Get-ChildItem $OutDir
