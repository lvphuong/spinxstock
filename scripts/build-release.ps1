<#
.SYNOPSIS
  Build bản phát hành spinxstock cho Windows: sidecar Python (PyInstaller) + app Tauri + bộ cài.

.DESCRIPTION
  1. Kiểm tra số phiên bản khớp nhau (pyproject, Cargo.toml, tauri.conf.json, package.json).
  2. Đóng gói sidecar: backend-python/dist/spinx-backend/ (PyInstaller, một thư mục).
  3. Kiểm thử nhanh sidecar đã đóng gói (bắt tay, lifeline, nạp BCTC có OCR thật).
  4. pnpm tauri build với tauri.release.conf.json (sidecar đi kèm dưới dạng tài nguyên sidecar/).
  5. In đường dẫn, dung lượng và SHA-256 của bộ cài.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\build-release.ps1
  powershell -ExecutionPolicy Bypass -File scripts\build-release.ps1 -SkipSidecar -NoBundle
#>
param(
  [switch]$SkipSidecar,   # dùng lại backend-python/dist/spinx-backend đã có
  [switch]$SkipSmokeTest, # bỏ bước 3
  [switch]$NoBundle       # chỉ build exe (target/release), không tạo bộ cài
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$backend = Join-Path $root 'backend-python'
$frontend = Join-Path $root 'frontend-rust'
$tauriDir = Join-Path $frontend 'src-tauri'

function Invoke-Step([string]$title, [scriptblock]$action) {
  Write-Host "==> $title" -ForegroundColor Cyan
  & $action
  if ($LASTEXITCODE -ne 0) { throw "Bước '$title' lỗi (mã thoát $LASTEXITCODE)" }
}

function Get-FirstMatch([string]$path, [string]$pattern) {
  $match = Select-String -Path $path -Pattern $pattern | Select-Object -First 1
  if (-not $match) { throw "Không đọc được phiên bản trong $path" }
  return $match.Matches[0].Groups[1].Value
}

# 1. Phiên bản
$versions = [ordered]@{
  'backend-python/pyproject.toml'       = Get-FirstMatch (Join-Path $backend 'pyproject.toml') '^version = "(.+)"'
  'src-tauri/Cargo.toml'                = Get-FirstMatch (Join-Path $tauriDir 'Cargo.toml') '^version = "(.+)"'
  'src-tauri/tauri.conf.json'           = (Get-Content (Join-Path $tauriDir 'tauri.conf.json') -Raw -Encoding UTF8 | ConvertFrom-Json).version
  'frontend-rust/package.json'          = (Get-Content (Join-Path $frontend 'package.json') -Raw -Encoding UTF8 | ConvertFrom-Json).version
}
$versions.GetEnumerator() | ForEach-Object { Write-Host ("    {0,-34} {1}" -f $_.Key, $_.Value) }
if (@($versions.Values | Select-Object -Unique).Count -ne 1) { throw 'Số phiên bản không khớp nhau' }
$version = @($versions.Values)[0]

# 2. Sidecar
$sidecarExe = Join-Path $backend 'dist\spinx-backend\spinx-backend.exe'
if (-not $SkipSidecar) {
  Push-Location $backend
  try {
    Invoke-Step 'Đóng gói sidecar Python (PyInstaller)' {
      uv run --group package pyinstaller packaging/spinx-backend.spec --noconfirm --distpath dist --workpath build/pyinstaller --log-level WARN
    }
  } finally { Pop-Location }
}
if (-not (Test-Path $sidecarExe)) { throw "Chưa có sidecar đóng gói: $sidecarExe" }

# 3. Kiểm thử nhanh sidecar đóng gói
if (-not $SkipSmokeTest) {
  Push-Location $backend
  $env:SPINX_SIDECAR_EXE = $sidecarExe
  try {
    Invoke-Step 'Kiểm thử sidecar đóng gói' {
      uv run pytest tests/test_sidecar_process.py tests/test_packaged_sidecar.py -q
    }
  } finally {
    Remove-Item Env:SPINX_SIDECAR_EXE -ErrorAction SilentlyContinue
    Pop-Location
  }
}

# 4. App Tauri + bộ cài
# Không để đường dẫn của máy build lọt vào exe. Nếu không remap, vị trí panic của các crate trong
# C:\Users\<tên>\.cargo\registry sẽ chứa tên đăng nhập Windows. Dùng CARGO_ENCODED_RUSTFLAGS
# (phân tách bằng \x1f) để đường dẫn có dấu cách vẫn đúng.
$previousRustFlags = $env:CARGO_ENCODED_RUSTFLAGS
$env:CARGO_ENCODED_RUSTFLAGS = @(
  "--remap-path-prefix=$env:USERPROFILE=~",
  "--remap-path-prefix=$root=spinxstock"
) -join [char]0x1f
Push-Location $frontend
try {
  $tauriArgs = @('tauri', 'build', '--config', 'src-tauri/tauri.release.conf.json')
  if ($NoBundle) { $tauriArgs += '--no-bundle' }
  Invoke-Step 'Build app Tauri' { pnpm @tauriArgs }
} finally {
  $env:CARGO_ENCODED_RUSTFLAGS = $previousRustFlags
  Pop-Location
}
$userName = Split-Path $env:USERPROFILE -Leaf
$exeBytes = [IO.File]::ReadAllBytes((Join-Path $tauriDir 'target\release\spinxstock.exe'))
$exeText = [Text.Encoding]::GetEncoding(28591).GetString($exeBytes) # Latin-1: một byte = một ký tự
$leaks = [regex]::Matches($exeText, [regex]::Escape($userName), 'IgnoreCase').Count
if ($leaks -gt 0) { throw "spinxstock.exe vẫn chứa tên người dùng '$userName' ($leaks chỗ)" }

# 5. Kết quả
$release = Join-Path $tauriDir 'target\release'
$artifacts = @(Get-Item (Join-Path $release 'spinxstock.exe'))
if (-not $NoBundle) {
  $artifacts += Get-ChildItem (Join-Path $release 'bundle') -Recurse -Include '*.exe', '*.msi'
}
Write-Host "==> spinxstock $version" -ForegroundColor Green
foreach ($file in $artifacts) {
  $hash = (Get-FileHash $file.FullName -Algorithm SHA256).Hash.ToLower()
  Write-Host ("    {0,8:N1} MB  {1}`n                 sha256 {2}" -f ($file.Length / 1MB), $file.FullName, $hash)
}
