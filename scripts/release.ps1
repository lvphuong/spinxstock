# Build bản Windows trên máy này và thêm vào bản phát hành trên repo spinxstock-releases.
#
#   powershell -ExecutionPolicy Bypass -File scripts\release.ps1 0.2.0 [-Notes notes.md] [-DryRun] [-SkipTests]
#
# Các cờ của release.sh cũng dùng được: --notes notes.md, --dry-run, --skip-tests.
# Bản macOS build trên máy Mac bằng scripts/release.sh. Bên nào chạy trước thì tạo bản phát hành;
# cả hai cùng cập nhật SHA256SUMS.txt của nó.
#
# Cần: những gì scripts\build-release.ps1 cần (Rust MSVC, VS Build Tools, uv, Node, pnpm) và
# GitHub CLI đã đăng nhập (gh auth login).
#
# Giữ tệp này ở dạng UTF-8 có BOM: Windows PowerShell 5.1 đọc tệp không BOM như ANSI, và chữ
# tiếng Việt khi đó làm hỏng cú pháp.
param(
    [Parameter(Mandatory = $true, Position = 0)][string]$Version,
    [string]$Notes = "",
    [switch]$DryRun,
    [switch]$SkipTests,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest
)
$ErrorActionPreference = "Stop"
for ($i = 0; $i -lt $Rest.Count; $i++) {
    switch ($Rest[$i]) {
        "--notes" { if (++$i -ge $Rest.Count) { throw "--notes cần tên tệp." }; $Notes = $Rest[$i] }
        "--dry-run" { $DryRun = [switch]$true }
        "--skip-tests" { $SkipTests = [switch]$true }
        default { throw "Thừa tham số: $($Rest[$i])" }
    }
}
if ($Notes) {
    if (-not (Test-Path $Notes -PathType Leaf)) { throw "Không có tệp ghi chú $Notes." }
    $Notes = (Resolve-Path $Notes).Path # trước khi đổi thư mục: đường dẫn tương đối tính từ chỗ gọi
}
$Root = Split-Path $PSScriptRoot -Parent
Set-Location $Root

$Repo = if ($env:SPINXSTOCK_RELEASE_REPO) { $env:SPINXSTOCK_RELEASE_REPO } else { "lvphuong/spinxstock-releases" }
$Version = $Version.TrimStart("v")
if ($Version -notmatch '^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$') { throw "Phiên bản cần dạng X.Y.Z." }
$Tag = "v$Version"
function Step($text) { Write-Host "`n==> $text" -ForegroundColor Green }
function Run { param([Parameter(ValueFromRemainingArguments = $true)]$Command)
    & $Command[0] @($Command | Select-Object -Skip 1)
    if ($LASTEXITCODE -ne 0) { throw "Lệnh lỗi: $($Command -join ' ')" }
}
# Run a command whose failure is an answer, not an error. Returns its output, or $null when it fails.
# (Windows PowerShell 5.1 turns a native command's stderr into an error under "Stop".)
function Probe { param([Parameter(ValueFromRemainingArguments = $true)]$Command)
    $saved = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { $out = & $Command[0] @($Command | Select-Object -Skip 1) 2> $null } finally { $ErrorActionPreference = $saved }
    if ($LASTEXITCODE -ne 0) { return $null }
    if ($null -eq $out) { return "" }
    return ($out -join "`n")
}
function InDir($dir, [scriptblock]$action) {
    Push-Location (Join-Path $Root $dir)
    try { & $action } finally { Pop-Location }
}

Step "Kiểm tra điều kiện"
foreach ($tool in "gh", "uv", "pnpm", "cargo") {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "Thiếu $tool trong PATH." }
}
if ($null -eq (Probe gh auth status)) { throw "Chưa đăng nhập gh. Chạy: gh auth login" }
if ($null -eq (Probe gh repo view $Repo)) { throw "Không truy cập được repo $Repo." }
if (Probe git status --porcelain) { Write-Host "Lưu ý: còn thay đổi chưa commit; bản phát hành build từ working tree hiện tại." }

# A newer published version must not be shadowed. The same version may be rebuilt to add or replace Windows.
$Latest = Probe gh release view --repo $Repo --json tagName -q .tagName
if ($Latest) {
    if ([version]$Latest.TrimStart("v") -gt [version]$Version) { throw "Đã phát hành $Latest, mới hơn $Version." }
    Write-Host "Bản mới nhất đang phát hành: $Latest"
} else {
    Write-Host "Chưa có bản phát hành nào trên $Repo."
}

Step "Đặt phiên bản $Version"
Run uv run --no-project python scripts/version.py set $Version
InDir backend-python { Run uv lock --quiet }
InDir frontend-rust\src-tauri { if ($null -eq (Probe cargo update --workspace --offline)) { Run cargo update --workspace } }
# openapi.json ghi phiên bản của sidecar ở info.version; test_contracts đòi nó khớp.
$env:PYTHONIOENCODING = "utf-8"
InDir backend-python { Run uv run --quiet python -m spinx_backend.tools.export_schema | Out-Null }
if (Probe git status --porcelain backend-python/pyproject.toml frontend-rust contracts) {
    Write-Host "Nhớ commit thay đổi phiên bản (pyproject.toml, uv.lock, Cargo.toml, Cargo.lock, tauri.conf.json, package.json, openapi.json)."
}

Step "Cài dependency"
InDir backend-python { Run uv sync --group package --quiet }
InDir frontend-rust { Run pnpm install --frozen-lockfile --silent }

if (-not $SkipTests) {
    Step "Kiểm thử"
    InDir backend-python { Run uv run pytest -q }
    InDir frontend-rust\src-tauri { Run cargo test --quiet }
    InDir frontend-rust { Run pnpm test }
}

Step "Build Windows x64"
& (Join-Path $PSScriptRoot "build-release.ps1")

$Name = "spinxstock_${Version}_x64-setup.exe"
$Setup = Join-Path $Root "frontend-rust\src-tauri\target\release\bundle\nsis\$Name"
if (-not (Test-Path $Setup)) { throw "Không thấy $Setup." }
$Out = Join-Path $Root "dist\release\$Tag"
if (Test-Path $Out) { Remove-Item -Recurse -Force $Out }
New-Item -ItemType Directory -Force $Out | Out-Null
Copy-Item $Setup $Out

Step "Cập nhật SHA256SUMS.txt"
# Giữ dòng của bản macOS nếu nó đã được phát hành trước cho phiên bản này.
$Sums = Join-Path $Out "SHA256SUMS.txt"
$null = Probe gh release download $Tag --repo $Repo --pattern SHA256SUMS.txt --dir $Out
$lines = @()
if (Test-Path $Sums) {
    $lines = @(Get-Content $Sums | Where-Object { $p = $_ -split '\s+'; $p.Count -eq 2 -and $p[1] -ne $Name })
}
$hash = (Get-FileHash (Join-Path $Out $Name) -Algorithm SHA256).Hash.ToLower()
$lines += "$hash  $Name"
$lines = @($lines | Sort-Object { ($_ -split '\s+')[1] })
# LF và không BOM, để `shasum -a 256 -c SHA256SUMS.txt` đọc được.
[IO.File]::WriteAllText($Sums, (($lines -join "`n") + "`n"))
Get-Content $Sums

if ($DryRun) {
    Step "Chạy thử xong, không tải lên"
    Get-ChildItem $Out | Format-Table Name, Length
    exit 0
}

Step "Tải lên $Repo $Tag"
if ($null -eq (Probe gh release view $Tag --repo $Repo)) {
    if ($Notes) { Run gh release create $Tag --repo $Repo --title "spinxstock $Version" --notes-file $Notes --latest }
    else { Run gh release create $Tag --repo $Repo --title "spinxstock $Version" --notes "spinxstock $Version" --latest }
} elseif ($Notes) {
    Run gh release edit $Tag --repo $Repo --notes-file $Notes
}
Run gh release upload $Tag --repo $Repo --clobber (Join-Path $Out $Name) $Sums
Run gh release edit $Tag --repo $Repo --latest
Write-Host "Đã phát hành Windows $Version`: https://github.com/$Repo/releases/tag/$Tag"
Write-Host "Bản macOS: chạy ./scripts/release.sh $Version trên máy Mac."
