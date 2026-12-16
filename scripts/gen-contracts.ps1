<#
.SYNOPSIS
  Regenerate the wire contracts from the Pydantic models (the single source of truth).

.DESCRIPTION
  1. backend-python: Pydantic -> contracts/schema/contracts.schema.json + openapi.json
  2. frontend-rust:  JSON Schema -> src/ipc/generated/contracts.ts
  3. Rust picks the schema up at compile time (typify::import_types! in src-tauri/src/contracts.rs),
     so `cargo build` is the check for that side.

.PARAMETER Check
  Do not write anything; exit 1 if a generated file is stale (use before committing / in CI).

.EXAMPLE
  ./scripts/gen-contracts.ps1
  ./scripts/gen-contracts.ps1 -Check
#>
param([switch]$Check)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"

function Invoke-Step([string]$Name, [string]$Dir, [scriptblock]$Body) {
    Write-Host "==> $Name" -ForegroundColor Cyan
    Push-Location $Dir
    try {
        & $Body
        if ($LASTEXITCODE -ne 0) { throw "$Name thất bại (exit $LASTEXITCODE)" }
    }
    finally {
        Pop-Location
    }
}

$pyArgs = @("run", "python", "-m", "spinx_backend.tools.export_schema")
$tsArgs = @("scripts/gen-contracts-ts.mjs")
if ($Check) {
    $pyArgs += "--check"
    $tsArgs += "--check"
}

Invoke-Step "Pydantic -> JSON Schema" (Join-Path $root "backend-python") { uv @pyArgs }
Invoke-Step "JSON Schema -> TypeScript" (Join-Path $root "frontend-rust") { node @tsArgs }

if ($Check) {
    Write-Host "Hợp đồng đã đồng bộ." -ForegroundColor Green
}
else {
    Write-Host "Xong. Chạy 'cargo build' trong frontend-rust/src-tauri để Rust nhận schema mới." -ForegroundColor Green
}
